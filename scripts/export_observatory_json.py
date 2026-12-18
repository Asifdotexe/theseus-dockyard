"""Export compact, deterministic JSON payloads for the Theseus Web Observatory."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import cast

import duckdb

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import analyze_entropy, freeze_base_sample, generate_quarterly_report

JsonDict = dict[str, object]


def _repo_slug(repo_id: str) -> str:
    return repo_id.replace("/", "__").replace("\\", "__")


def _as_dict(value: object) -> JsonDict:
    return cast(JsonDict, value) if isinstance(value, dict) else {}


def _as_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _as_int(value: object, default: int = 0) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def _as_float(value: object, default: float = 0.0) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def _write_compact_json(path: Path, payload: JsonDict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(json.dumps(payload, sort_keys=True, separators=(",", ":")), encoding="utf-8")


def export_observatory_json(
    warehouse_dir: Path | None = None,
    out_dir: Path | None = None,
    quarter: str | None = None,
    prev_analysis_path: Path | None = None,
    base_sample_path: Path | None = None,
) -> tuple[Path, list[Path]]:
    """Export ``index.json`` and per-repo ``repos/<slug>.json`` files for Theseus UI.

    :param warehouse_dir: Directory containing Parquet tables and ``entropy_analysis.json``.
    :param out_dir: Destination directory (defaults to ``warehouse/observatory_export``).
    :param quarter: Optional quarter label (defaults to current UTC quarter).
    :param prev_analysis_path: Optional prior-quarter ``entropy_analysis.json`` for QoQ deltas.
    """
    resolved_warehouse = warehouse_dir or Path("warehouse")
    resolved_out = out_dir or (resolved_warehouse / "observatory_export")
    resolved_quarter = quarter or generate_quarterly_report.default_quarter()

    base_sample_meta: JsonDict | None = None
    tmp_ctx = tempfile.TemporaryDirectory()
    active_warehouse = resolved_warehouse
    if base_sample_path is not None:
        filtered_dir = Path(tmp_ctx.name) / "filtered_warehouse"
        base_sample_meta = freeze_base_sample.prepare_filtered_warehouse(
            resolved_warehouse, base_sample_path, filtered_dir
        )
        active_warehouse = filtered_dir

    snapshots_path = active_warehouse / "snapshots.parquet"
    if not snapshots_path.exists():
        tmp_ctx.cleanup()
        raise FileNotFoundError(f"Missing required Parquet table: {snapshots_path}")

    if base_sample_path is not None:
        entropy = analyze_entropy.analyze_entropy(
            warehouse_dir=active_warehouse,
            output_path=active_warehouse / "entropy_analysis.json",
        )
    else:
        entropy_path = resolved_warehouse / "entropy_analysis.json"
        if entropy_path.exists():
            entropy = _as_dict(cast(object, json.loads(entropy_path.read_text(encoding="utf-8"))))
        else:
            entropy = analyze_entropy.analyze_entropy(warehouse_dir=resolved_warehouse, output_path=entropy_path)

    runs_status = generate_quarterly_report.load_runs_status(resolved_warehouse / "runs.db")
    activity_path = active_warehouse / "snapshot_activity.parquet"
    metadata_path = active_warehouse / "repos_metadata.parquet"
    deps_path = active_warehouse / "dependencies.parquet"
    fossils_path = active_warehouse / "fossils_metadata.parquet"

    with duckdb.connect() as conn:
        snap_rows = cast(
            list[tuple[object, ...]],
            conn.execute(
                f"""
                SELECT
                    repo_id,
                    snapshot_date,
                    SUM(CASE WHEN file_category = 'source' THEN line_count ELSE 0 END)::BIGINT AS source_lines,
                    SUM(CASE WHEN file_category = 'test' THEN line_count ELSE 0 END)::BIGINT AS test_lines,
                    SUM(line_count)::BIGINT AS total_lines,
                    ROUND(
                        SUM(CASE WHEN file_category = 'source'
                            THEN (CAST(substr(snapshot_date, 1, 4) AS DOUBLE) - author_year) * line_count
                            ELSE 0 END)
                        / NULLIF(SUM(CASE WHEN file_category = 'source' THEN line_count ELSE 0 END), 0),
                        4
                    ) AS mean_age_years
                FROM '{snapshots_path.as_posix()}'
                GROUP BY repo_id, snapshot_date
                ORDER BY repo_id, snapshot_date
                """
            ).fetchall(),
        )

        activity_map: dict[tuple[str, str], tuple[int, int, bool]] = {}
        if activity_path.exists():
            act_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT repo_id, snapshot_date, commits_in_month, unique_authors_in_month, is_bulk_event_suspected
                    FROM '{activity_path.as_posix()}'
                    """
                ).fetchall(),
            )
            for r in act_rows:
                activity_map[(_as_str(r[0]), _as_str(r[1]))] = (_as_int(r[2]), _as_int(r[3]), bool(r[4]))

        meta_map: dict[str, JsonDict] = {}
        if metadata_path.exists():
            meta_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT repo_id, primary_language, era_cohort, spdx_id, stargazer_count, url
                    FROM '{metadata_path.as_posix()}'
                    """
                ).fetchall(),
            )
            for r in meta_rows:
                meta_map[_as_str(r[0])] = {
                    "primary_language": _as_str(r[1]),
                    "era_cohort": _as_str(r[2]),
                    "spdx_id": _as_str(r[3]),
                    "stargazer_count": _as_int(r[4]),
                    "url": _as_str(r[5]),
                }

        fossils_by_repo: dict[str, list[JsonDict]] = defaultdict(list)
        if fossils_path.exists():
            f_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT repo_id, fossil_type, year, file_path, file_category, commit_sha, line_number
                    FROM '{fossils_path.as_posix()}'
                    ORDER BY repo_id, fossil_type
                    """
                ).fetchall(),
            )
            for r in f_rows:
                fossil_entry: JsonDict = {
                    "fossil_type": _as_str(r[1]),
                    "year": _as_str(r[2]),
                    "file_path": _as_str(r[3]),
                    "file_category": _as_str(r[4]),
                    "commit_sha": _as_str(r[5]),
                    "line_number": _as_int(r[6]),
                }
                assert "content" not in fossil_entry
                fossils_by_repo[_as_str(r[0])].append(fossil_entry)

        top_deps_by_repo: dict[str, list[JsonDict]] = defaultdict(list)
        if deps_path.exists():
            dep_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    WITH latest_dep AS (
                        SELECT repo_id, MAX(snapshot_date) AS max_date
                        FROM '{deps_path.as_posix()}'
                        GROUP BY repo_id
                    )
                    SELECT d.repo_id, d.ecosystem, d.package, d.version_spec, d.dep_kind
                    FROM '{deps_path.as_posix()}' d
                    JOIN latest_dep l ON d.repo_id = l.repo_id AND d.snapshot_date = l.max_date
                    ORDER BY d.repo_id, d.package
                    """
                ).fetchall(),
            )
            for r in dep_rows:
                repo_id = _as_str(r[0])
                if len(top_deps_by_repo[repo_id]) < 25:
                    top_deps_by_repo[repo_id].append(
                        {
                            "ecosystem": _as_str(r[1]),
                            "package": _as_str(r[2]),
                            "version_spec": _as_str(r[3]),
                            "dep_kind": _as_str(r[4]),
                        }
                    )

    timelines_by_repo: dict[str, list[JsonDict]] = defaultdict(list)
    for r in snap_rows:
        repo_id = _as_str(r[0])
        snap_date = _as_str(r[1])
        commits, authors, is_bulk = activity_map.get((repo_id, snap_date), (0, 0, False))
        timelines_by_repo[repo_id].append(
            {
                "snapshot_date": snap_date,
                "source_lines": _as_int(r[2]),
                "test_lines": _as_int(r[3]),
                "total_lines": _as_int(r[4]),
                "mean_age_years": round(_as_float(r[5]), 4),
                "commits_in_month": commits,
                "unique_authors_in_month": authors,
                "is_bulk_event_suspected": is_bulk,
            }
        )

    repos_index: list[JsonDict] = []
    repo_files: list[Path] = []
    repos_dir = resolved_out / "repos"

    for repo_id in sorted(timelines_by_repo):
        timeline = timelines_by_repo[repo_id]
        latest = timeline[-1]
        meta = meta_map.get(repo_id, {})
        scrape_status = "completed" if (not runs_status or runs_status.get(repo_id) == "completed") else "partial"
        slug = _repo_slug(repo_id)

        repos_index.append(
            {
                "repo_id": repo_id,
                "slug": slug,
                "scrape_status": scrape_status,
                "primary_language": meta.get("primary_language", ""),
                "era_cohort": meta.get("era_cohort", ""),
                "spdx_id": meta.get("spdx_id", ""),
                "stargazer_count": meta.get("stargazer_count", 0),
                "latest_snapshot": latest["snapshot_date"],
                "latest_source_lines": latest["source_lines"],
                "latest_mean_age_years": latest["mean_age_years"],
                "months_captured": len(timeline),
            }
        )

        repo_payload: JsonDict = {
            "repo_id": repo_id,
            "slug": slug,
            "scrape_status": scrape_status,
            "metadata": meta,
            "timeline": timeline,
            "fossils": fossils_by_repo.get(repo_id, []),
            "top_dependencies": top_deps_by_repo.get(repo_id, []),
        }
        repo_path = repos_dir / f"{slug}.json"
        _write_compact_json(repo_path, repo_payload)
        repo_files.append(repo_path)

    completed_count = sum(1 for r in repos_index if r["scrape_status"] == "completed")
    partial_count = len(repos_index) - completed_count
    index_payload: JsonDict = {
        "quarter": resolved_quarter,
        "corpus_summary": {
            "total_repos": len(repos_index),
            "completed_repos": completed_count,
            "partial_repos": partial_count,
        },
        "macro_entropy": {
            "overall_source": entropy.get("overall_source", {}),
            "pre_llm_vs_ai_era": entropy.get("pre_llm_vs_ai_era", {}),
            "bulk_sensitivity": entropy.get("bulk_sensitivity", {}),
        },
        "by_category": entropy.get("by_category", {}),
        "by_language": entropy.get("by_language", {}),
        "effective_age_timeseries": entropy.get("effective_age_timeseries", []),
        "repos": repos_index,
    }
    if base_sample_meta is not None:
        index_payload["base_sample"] = base_sample_meta
    if prev_analysis_path is not None:
        if not prev_analysis_path.exists():
            tmp_ctx.cleanup()
            raise FileNotFoundError(f"Missing prior entropy analysis: {prev_analysis_path}")
        prev_entropy = _as_dict(cast(object, json.loads(prev_analysis_path.read_text(encoding="utf-8"))))
        index_payload["qoq_deltas"] = generate_quarterly_report.compute_qoq_deltas(entropy, prev_entropy)
    index_path = resolved_out / "index.json"
    _write_compact_json(index_path, index_payload)
    tmp_ctx.cleanup()
    return index_path, repo_files


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for observatory JSON export."""
    parser = argparse.ArgumentParser(description="Export compact deterministic JSONs for Theseus Web Observatory.")
    _ = parser.add_argument("--warehouse-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument("--out-dir", type=Path, default=None)
    _ = parser.add_argument("--quarter", type=str, default=None)
    _ = parser.add_argument("--prev-analysis", type=Path, default=None)
    _ = parser.add_argument("--base-sample", type=Path, default=None)
    return parser.parse_args(argv)


def main() -> int:
    """Run observatory JSON export CLI."""
    args = parse_args()
    try:
        index_path, repo_files = export_observatory_json(
            warehouse_dir=cast(Path, args.warehouse_dir),
            out_dir=cast(Path | None, args.out_dir),
            quarter=cast(str | None, args.quarter),
            prev_analysis_path=cast(Path | None, args.prev_analysis),
            base_sample_path=cast(Path | None, args.base_sample),
        )
    except (FileNotFoundError, duckdb.Error) as error:
        print(f"[FAIL] Observatory JSON export failed: {error}", file=sys.stderr)
        return 1

    print(f"[OK]   Exported {index_path} and {len(repo_files)} repo JSONs.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

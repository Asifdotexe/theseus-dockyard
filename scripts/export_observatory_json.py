"""Export compact, deterministic, contract-validated JSON payloads for the Theseus Web Observatory."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

import duckdb

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import (
    analyze_entropy,
    freeze_base_sample,
    generate_quarterly_report,
    observatory_contract,
    warehouse_telemetry,
)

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


def _derive_year(quarter: str, explicit_year: int | None) -> int:
    if explicit_year is not None:
        return explicit_year
    digits = "".join(ch for ch in quarter[:4] if ch.isdigit())
    if len(digits) == 4:
        return int(digits)
    return datetime.now(timezone.utc).year


def _serialize_compact(payload: JsonDict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _write_serialized(path: Path, serialized: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _ = path.write_text(serialized, encoding="utf-8")


def export_observatory_json(
    warehouse_dir: Path | None = None,
    out_dir: Path | None = None,
    quarter: str | None = None,
    prev_analysis_path: Path | None = None,
    base_sample_path: Path | None = None,
    year: int | None = None,
    timings_out: dict[str, float] | None = None,
) -> tuple[Path, list[Path]]:
    """Export ``index.json``, ``telemetry.json``, and per-repo ``repos/<slug>.json`` files.

    :param warehouse_dir: Directory containing Parquet tables and ``entropy_analysis.json``.
    :param out_dir: Destination directory (defaults to ``warehouse/observatory_export``).
    :param quarter: Optional quarter label (defaults to current UTC quarter).
    :param prev_analysis_path: Optional prior-quarter ``entropy_analysis.json`` for QoQ deltas.
    :param base_sample_path: Optional frozen base sample manifest JSON.
    :param year: Optional wrapped/telemetry year (defaults to year parsed from ``quarter``).
    :param timings_out: Optional dict populated with phase timings in milliseconds.
    """
    resolved_warehouse = warehouse_dir or Path("warehouse")
    resolved_out = out_dir or (resolved_warehouse / "observatory_export")
    resolved_quarter = quarter or generate_quarterly_report.default_quarter()
    resolved_year = _derive_year(resolved_quarter, year)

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
    ai_path = active_warehouse / "ai_commits.parquet"

    t_duck_start = time.perf_counter()
    with duckdb.connect() as conn:
        # Single-pass scan over snapshots.parquet for both timeline totals and author_year strata
        snap_strata_rows = cast(
            list[tuple[object, ...]],
            conn.execute(
                f"""
                SELECT
                    repo_id,
                    snapshot_date,
                    author_year,
                    SUM(CASE WHEN file_category = 'source' THEN line_count ELSE 0 END)::BIGINT AS source_lines,
                    SUM(CASE WHEN file_category = 'test' THEN line_count ELSE 0 END)::BIGINT AS test_lines,
                    SUM(line_count)::BIGINT AS total_lines
                FROM '{snapshots_path.as_posix()}'
                GROUP BY repo_id, snapshot_date, author_year
                ORDER BY repo_id, snapshot_date, author_year
                """
            ).fetchall(),
        )

        activity_map: dict[tuple[str, str], tuple[int, int, bool, int]] = {}
        repo_activity_totals: dict[str, tuple[int, int]] = defaultdict(lambda: (0, 0))
        if activity_path.exists():
            act_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        repo_id,
                        snapshot_date,
                        commits_in_month,
                        unique_authors_in_month,
                        is_bulk_event_suspected,
                        COALESCE(bot_commits_in_month, 0)::INTEGER AS bot_commits_in_month
                    FROM '{activity_path.as_posix()}'
                    """
                ).fetchall(),
            )
            for r in act_rows:
                rid = _as_str(r[0])
                c_mo = _as_int(r[2])
                b_mo = _as_int(r[5])
                activity_map[(rid, _as_str(r[1]))] = (c_mo, _as_int(r[3]), bool(r[4]), b_mo)
                prev_c, prev_b = repo_activity_totals[rid]
                repo_activity_totals[rid] = (prev_c + c_mo, prev_b + b_mo)

        ai_month_map: dict[tuple[str, str], tuple[int, int]] = {}
        ai_repo_agg: dict[str, tuple[int, int, int, int, int]] = {}
        ai_top_agent: dict[str, str] = {}
        if ai_path.exists():
            ai_posix = ai_path.as_posix()
            ai_mo_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        repo_id,
                        snapshot_date,
                        COALESCE(ai_commits_in_month, 0)::INTEGER AS ai_c,
                        COALESCE(ai_bot_commits, 0)::INTEGER AS ai_bot_c
                    FROM '{ai_posix}'
                    """
                ).fetchall(),
            )
            for r in ai_mo_rows:
                ai_month_map[(_as_str(r[0]), _as_str(r[1]))] = (_as_int(r[2]), _as_int(r[3]))

            ai_agg_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        repo_id,
                        COALESCE(SUM(total_commits), 0)::BIGINT AS total_c,
                        COALESCE(SUM(ai_commits_in_month), 0)::BIGINT AS ai_c,
                        COALESCE(SUM(ai_bot_commits), 0)::BIGINT AS ai_bot_c,
                        COALESCE(SUM(conventional_commits_in_month), 0)::BIGINT AS conv_c,
                        COALESCE(SUM(burst_commits_in_month), 0)::BIGINT AS burst_c
                    FROM '{ai_posix}'
                    GROUP BY repo_id
                    """
                ).fetchall(),
            )
            for r in ai_agg_rows:
                ai_repo_agg[_as_str(r[0])] = (
                    _as_int(r[1]),
                    _as_int(r[2]),
                    _as_int(r[3]),
                    _as_int(r[4]),
                    _as_int(r[5]),
                )

            agent_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    WITH unpacked AS (
                        SELECT repo_id, j.key AS family, SUM(CAST(j.value AS BIGINT)) AS commits
                        FROM '{ai_posix}', LATERAL json_each(ai_agent_json) AS j
                        WHERE ai_commits_in_month > 0
                        GROUP BY repo_id, family
                    ),
                    ranked AS (
                        SELECT
                            repo_id,
                            family,
                            commits,
                            ROW_NUMBER() OVER (PARTITION BY repo_id ORDER BY commits DESC, family ASC) AS rn
                        FROM unpacked
                        WHERE commits > 0
                    )
                    SELECT repo_id, family FROM ranked WHERE rn = 1
                    """
                ).fetchall(),
            )
            for r in agent_rows:
                raw_family = _as_str(r[1])
                ai_top_agent[_as_str(r[0])] = warehouse_telemetry.AGENT_LABELS.get(raw_family, raw_family)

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
    duckdb_ms = (time.perf_counter() - t_duck_start) * 1000.0

    # Fold single-pass snapshot+author_year rows into per-repo timelines with strata
    snap_acc: dict[tuple[str, str], dict[str, object]] = {}
    for r in snap_strata_rows:
        repo_id = _as_str(r[0])
        snap_date = _as_str(r[1])
        author_year = _as_int(r[2])
        src_l = _as_int(r[3])
        tst_l = _as_int(r[4])
        tot_l = _as_int(r[5])
        key = (repo_id, snap_date)
        acc = snap_acc.get(key)
        if acc is None:
            acc = {
                "source_lines": 0,
                "test_lines": 0,
                "total_lines": 0,
                "weighted_age": 0.0,
                "strata": {},
            }
            snap_acc[key] = acc
        acc["source_lines"] = cast(int, acc["source_lines"]) + src_l
        acc["test_lines"] = cast(int, acc["test_lines"]) + tst_l
        acc["total_lines"] = cast(int, acc["total_lines"]) + tot_l
        snap_yr = int(snap_date[:4])
        acc["weighted_age"] = cast(float, acc["weighted_age"]) + (snap_yr - author_year) * src_l
        if tot_l > 0:
            strata = cast(dict[str, int], acc["strata"])
            yr_key = str(author_year)
            strata[yr_key] = strata.get(yr_key, 0) + tot_l

    timelines_by_repo: dict[str, list[JsonDict]] = defaultdict(list)
    for (repo_id, snap_date), acc in sorted(snap_acc.items()):
        src_total = cast(int, acc["source_lines"])
        mean_age = round(cast(float, acc["weighted_age"]) / src_total, 4) if src_total > 0 else 0.0
        commits, authors, is_bulk, act_bot_c = activity_map.get((repo_id, snap_date), (0, 0, False, 0))
        ai_c, ai_bot_c = ai_month_map.get((repo_id, snap_date), (0, 0))
        bot_c = act_bot_c if act_bot_c > 0 else ai_bot_c
        timelines_by_repo[repo_id].append(
            {
                "snapshot_date": snap_date,
                "source_lines": src_total,
                "test_lines": cast(int, acc["test_lines"]),
                "total_lines": cast(int, acc["total_lines"]),
                "mean_age_years": mean_age,
                "commits_in_month": commits,
                "unique_authors_in_month": authors,
                "is_bulk_event_suspected": is_bulk,
                "strata": cast(dict[str, int], acc["strata"]),
                "ai_commits": ai_c,
                "bot_commits": bot_c,
            }
        )

    repos_index: list[JsonDict] = []
    repo_files: list[Path] = []
    repos_dir = resolved_out / "repos"

    serialize_ms = 0.0
    io_ms = 0.0
    validate_ms = 0.0

    for repo_id in sorted(timelines_by_repo):
        timeline = timelines_by_repo[repo_id]
        latest = timeline[-1]
        meta = meta_map.get(repo_id, {})
        scrape_status = "completed" if (not runs_status or runs_status.get(repo_id) == "completed") else "partial"
        slug = _repo_slug(repo_id)

        act_total_c, act_bot_c = repo_activity_totals.get(repo_id, (0, 0))
        ai_total_c, ai_c, ai_bot_c, conv_c, burst_c = ai_repo_agg.get(repo_id, (0, 0, 0, 0, 0))
        denom_c = ai_total_c if ai_total_c > 0 else act_total_c
        bot_total = act_bot_c if act_bot_c > 0 else ai_bot_c
        ai_share_pct = round(min(100.0, 100.0 * ai_c / denom_c), 2) if denom_c > 0 else 0.0
        bot_share_pct = round(min(100.0, 100.0 * bot_total / denom_c), 2) if denom_c > 0 else 0.0
        conv_pct = round(min(100.0, 100.0 * conv_c / denom_c), 2) if denom_c > 0 else 0.0
        burst_pct = round(min(100.0, 100.0 * burst_c / denom_c), 2) if denom_c > 0 else 0.0

        ai_summary: JsonDict = {
            "total_commits": denom_c,
            "ai_commits": ai_c,
            "ai_share_pct": ai_share_pct,
            "bot_share_pct": bot_share_pct,
            "conventional_pct": conv_pct,
            "burst_5m_pct": burst_pct,
            "top_agent": ai_top_agent.get(repo_id, ""),
        }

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
                "latest_ai_share": ai_share_pct,
                "latest_bot_share": bot_share_pct,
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
            "ai_summary": ai_summary,
        }

        t_val = time.perf_counter()
        _ = observatory_contract.validate_repo_payload(repo_payload)
        validate_ms += (time.perf_counter() - t_val) * 1000.0

        t_ser = time.perf_counter()
        serialized_repo = _serialize_compact(repo_payload)
        serialize_ms += (time.perf_counter() - t_ser) * 1000.0

        t_io = time.perf_counter()
        repo_path = repos_dir / f"{slug}.json"
        _write_serialized(repo_path, serialized_repo)
        io_ms += (time.perf_counter() - t_io) * 1000.0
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

    t_tel = time.perf_counter()
    telemetry_payload = warehouse_telemetry.build_telemetry_payload(active_warehouse, resolved_year)
    telemetry_ms = (time.perf_counter() - t_tel) * 1000.0

    t_val = time.perf_counter()
    _ = observatory_contract.validate_index_payload(index_payload)
    _ = observatory_contract.validate_telemetry_payload(telemetry_payload)
    validate_ms += (time.perf_counter() - t_val) * 1000.0

    t_ser = time.perf_counter()
    serialized_index = _serialize_compact(index_payload)
    serialized_telemetry = _serialize_compact(telemetry_payload)
    serialize_ms += (time.perf_counter() - t_ser) * 1000.0

    t_io = time.perf_counter()
    index_path = resolved_out / "index.json"
    telemetry_path = resolved_out / "telemetry.json"
    _write_serialized(index_path, serialized_index)
    _write_serialized(telemetry_path, serialized_telemetry)
    io_ms += (time.perf_counter() - t_io) * 1000.0

    if timings_out is not None:
        timings_out.update(
            {
                "duckdb_ms": round(duckdb_ms, 2),
                "telemetry_ms": round(telemetry_ms, 2),
                "validate_ms": round(validate_ms, 2),
                "serialize_ms": round(serialize_ms, 2),
                "io_ms": round(io_ms, 2),
            }
        )

    tmp_ctx.cleanup()
    return index_path, repo_files


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for observatory JSON export."""
    parser = argparse.ArgumentParser(description="Export compact deterministic JSONs for Theseus Web Observatory.")
    _ = parser.add_argument("--warehouse-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument("--out-dir", type=Path, default=None)
    _ = parser.add_argument("--quarter", type=str, default=None)
    _ = parser.add_argument("--year", type=int, default=None)
    _ = parser.add_argument("--prev-analysis", type=Path, default=None)
    _ = parser.add_argument("--base-sample", type=Path, default=None)
    return parser.parse_args(argv)


def main() -> int:
    """Run observatory JSON export CLI."""
    args = parse_args()
    timings: dict[str, float] = {}
    try:
        index_path, repo_files = export_observatory_json(
            warehouse_dir=cast(Path, args.warehouse_dir),
            out_dir=cast(Path | None, args.out_dir),
            quarter=cast(str | None, args.quarter),
            prev_analysis_path=cast(Path | None, args.prev_analysis),
            base_sample_path=cast(Path | None, args.base_sample),
            year=cast(int | None, args.year),
            timings_out=timings,
        )
    except (FileNotFoundError, duckdb.Error, observatory_contract.ContractValidationError) as error:
        print(f"[FAIL] Observatory JSON export failed: {error}", file=sys.stderr)
        return 1

    telemetry_path = index_path.parent / "telemetry.json"
    print(
        f"[OK]   Exported {index_path} ({index_path.stat().st_size:,} B), "
        f"{telemetry_path} ({telemetry_path.stat().st_size:,} B), "
        f"and {len(repo_files)} repo JSONs. Timings(ms): {timings}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

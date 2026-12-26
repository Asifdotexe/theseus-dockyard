"""Standardized metadata and Observatory parity gate for warehouse and release pipelines."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import cast

import duckdb

REQUIRED_TABLES: tuple[str, ...] = (
    "repos_metadata.parquet",
    "snapshots.parquet",
    "snapshot_activity.parquet",
    "dependencies.parquet",
    "fossils_metadata.parquet",
)


def verify_metadata_parity(
    warehouse_dir: Path,
    *,
    runs_db: Path | None = None,
    check_observatory: bool = True,
) -> tuple[int, int]:
    """Verify non-empty Parquet tables, ``repos_metadata`` completeness, and Observatory index parity.

    :param warehouse_dir: Directory containing consolidated warehouse Parquet tables.
    :param runs_db: Optional SQLite ``runs.db`` to verify every ``completed`` repo is present.
    :param check_observatory: When ``True``, verify ``observatory_export/index.json`` if present.
    :returns: Tuple of ``(total_metadata_rows, checked_completed_repos)``.
    :raises FileNotFoundError: If a required Parquet table or ``runs_db`` is missing.
    :raises ValueError: If any table is empty or metadata fields are blank/missing.
    """
    for table_name in REQUIRED_TABLES:
        table_path = warehouse_dir / table_name
        if not table_path.exists():
            raise FileNotFoundError(f"Missing required Parquet table: {table_path}")

    with duckdb.connect() as conn:
        for table_name in REQUIRED_TABLES:
            table_path = warehouse_dir / table_name
            row = conn.execute(f"SELECT COUNT(*) FROM '{table_path.as_posix()}'").fetchone()
            if row is None or cast(int, row[0]) == 0:
                raise ValueError(f"Parquet table is empty: {table_name}")

        meta_path = (warehouse_dir / "repos_metadata.parquet").as_posix()
        meta_rows = cast(
            list[tuple[str | None, str | None, str | None]],
            conn.execute(f"SELECT repo_id, primary_language, era_cohort FROM '{meta_path}'").fetchall(),
        )

    meta: dict[str, tuple[str, str]] = {}
    blank_rows: list[str] = []
    for rid, lang, era in meta_rows:
        rid_str = (rid or "").strip()
        lang_str = (lang or "").strip()
        era_str = (era or "").strip()
        if not rid_str or not lang_str or not era_str:
            blank_rows.append(rid_str or "<empty-repo-id>")
        else:
            meta[rid_str] = (lang_str, era_str)

    if blank_rows:
        raise ValueError(f"Blank repo_id/primary_language/era_cohort in repos_metadata.parquet: {blank_rows[:20]}")

    target_repos: set[str] = set(meta.keys())
    completed_count = 0
    if runs_db is not None:
        if not runs_db.exists():
            raise FileNotFoundError(f"Missing runs.db: {runs_db}")
        with sqlite3.connect(runs_db) as conn:
            completed = {
                cast(str, r[0])
                for r in conn.execute("SELECT repo_id FROM repo_runs WHERE status = 'completed'").fetchall()
            }
        missing = [rid for rid in sorted(completed) if rid not in meta]
        if missing:
            raise ValueError(f"Metadata parity check failed for completed repo(s): {missing}")
        target_repos = completed
        completed_count = len(completed)

    index_path = warehouse_dir / "observatory_export" / "index.json"
    if check_observatory and index_path.exists():
        payload = cast(dict[str, object], json.loads(index_path.read_text(encoding="utf-8")))
        raw_repos = payload.get("repos")
        if not isinstance(raw_repos, list):
            raise ValueError(f"Invalid Observatory index.json (missing 'repos' list): {index_path}")
        idx_map: dict[str, dict[str, object]] = {}
        for item in raw_repos:
            if isinstance(item, dict):
                rid_obj = item.get("repo_id")
                if isinstance(rid_obj, str) and rid_obj:
                    idx_map[rid_obj] = cast(dict[str, object], item)
        bad_ui = [
            rid
            for rid in sorted(target_repos)
            if rid in idx_map
            and (
                not (idx_map[rid].get("primary_language") or idx_map[rid].get("language"))
                or not (idx_map[rid].get("era_cohort") or idx_map[rid].get("era"))
            )
        ]
        if bad_ui:
            raise ValueError(f"Observatory index metadata missing for repo(s): {bad_ui[:20]}")

    telemetry_path = warehouse_dir / "observatory_export" / "telemetry.json"
    if check_observatory and telemetry_path.exists():
        tel_payload = cast(dict[str, object], json.loads(telemetry_path.read_text(encoding="utf-8")))
        hyps = tel_payload.get("hypotheses")
        expected_ids = ["H1", "H2", "H3", "H4", "H5", "H6"]
        required_hyp_keys = (
            "id",
            "question",
            "answer",
            "verdict",
            "effect_size",
            "magnitude",
            "method",
            "metric_name",
            "n_left",
            "n_right",
            "p_adj",
            "h0",
            "h1",
        )
        if not isinstance(hyps, list) or len(hyps) != len(expected_ids):
            got = len(hyps) if isinstance(hyps, list) else type(hyps).__name__
            raise ValueError(f"telemetry.json hypotheses must have 6 items (H1-H6), got {got}")
        actual_ids: list[str] = []
        for idx, item in enumerate(hyps):
            if not isinstance(item, dict):
                raise ValueError(f"telemetry.json hypotheses[{idx}] must be an object")
            missing_keys = [k for k in required_hyp_keys if k not in item]
            if missing_keys:
                raise ValueError(f"telemetry.json hypotheses[{idx}] missing keys: {missing_keys}")
            actual_ids.append(str(item.get("id", "")))
        if actual_ids != expected_ids:
            raise ValueError(f"telemetry.json hypotheses IDs mismatch: expected {expected_ids}, got {actual_ids}")

    return len(meta), completed_count


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for metadata parity verification."""
    parser = argparse.ArgumentParser(description="Verify warehouse Parquet & Observatory metadata parity.")
    _ = parser.add_argument("--warehouse-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument("--runs-db", type=Path, default=None)
    _ = parser.add_argument("--skip-observatory", action="store_true")
    return parser.parse_args(argv)


def main() -> int:
    """Run metadata parity verification CLI."""
    args = parse_args()
    try:
        total_meta, completed = verify_metadata_parity(
            cast(Path, args.warehouse_dir),
            runs_db=cast(Path | None, args.runs_db),
            check_observatory=not bool(cast(object, args.skip_observatory)),
        )
    except (FileNotFoundError, ValueError, duckdb.Error, sqlite3.Error, json.JSONDecodeError) as err:
        print(f"[FAIL] Metadata parity check failed: {err}", file=sys.stderr)
        return 1

    print(f"[OK]   Metadata parity verified ({total_meta} metadata rows, {completed} completed run(s) checked).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

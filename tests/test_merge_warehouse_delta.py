"""Integration tests for scripts/merge_warehouse_delta.py."""

from __future__ import annotations

from pathlib import Path

import duckdb

from scripts import merge_warehouse_delta


def _write_table(path: Path, rows: list[tuple[str, int]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as conn:
        _ = conn.execute("CREATE TABLE t (repo_id VARCHAR, val INTEGER)")
        _ = conn.executemany("INSERT INTO t VALUES (?, ?)", rows)
        _ = conn.execute(f"COPY t TO '{path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")


def test_merge_warehouse_delta_preserves_base_and_replaces_delta(tmp_path: Path) -> None:
    base_dir = tmp_path / "base"
    delta_dir = tmp_path / "delta"
    out_dir = tmp_path / "out"

    _write_table(base_dir / "repos_metadata.parquet", [("org/base-1", 1), ("org/updated", 10)])
    _write_table(delta_dir / "repos_metadata.parquet", [("org/updated", 20), ("org/new-1", 30)])
    _write_table(base_dir / "snapshots.parquet", [("org/base-1", 100)])
    _write_table(delta_dir / "ai_commits.parquet", [("org/new-1", 5)])

    written = merge_warehouse_delta.merge_warehouse_delta(base_dir, delta_dir, out_dir)
    assert set(written) == {"repos_metadata.parquet", "snapshots.parquet", "ai_commits.parquet"}

    with duckdb.connect() as conn:
        merged_rows = conn.execute(
            f"SELECT repo_id, val FROM '{(out_dir / 'repos_metadata.parquet').as_posix()}' ORDER BY repo_id"
        ).fetchall()
        snap_rows = conn.execute(f"SELECT repo_id, val FROM '{(out_dir / 'snapshots.parquet').as_posix()}'").fetchall()
        ai_rows = conn.execute(f"SELECT repo_id, val FROM '{(out_dir / 'ai_commits.parquet').as_posix()}'").fetchall()

    assert merged_rows == [("org/base-1", 1), ("org/new-1", 30), ("org/updated", 20)]
    assert snap_rows == [("org/base-1", 100)]
    assert ai_rows == [("org/new-1", 5)]

"""Integration tests for scripts/merge_warehouse_delta.py."""

from __future__ import annotations

from pathlib import Path

import duckdb

from scripts import build_corpus, merge_warehouse_delta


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


def test_delta_repos_metadata_preserves_language_era_and_stars(tmp_path: Path) -> None:
    base_dir = tmp_path / "base"
    delta_dir = tmp_path / "delta"
    out_dir = tmp_path / "out"

    base_record = {
        "repo_id": "org/base-1",
        "url": "https://github.com/org/base-1",
        "default_branch": "main",
        "spdx_id": "MIT",
        "license_name": "MIT License",
        "primary_language": "Python",
        "era_cohort": "pre_2018",
        "stratum_language": "python",
        "created_at": "2017-01-01T00:00:00Z",
        "pushed_at": "2026-01-01T00:00:00Z",
        "stargazer_count": 500,
        "fork_count": 50,
        "watchers_count": 10,
        "is_fork": False,
        "is_archived": False,
        "is_mirror": False,
        "disk_usage_kb": 1000,
        "topics": ["cli"],
        "latest_release_tag": "v1.0.0",
        "latest_release_at": "2025-01-01T00:00:00Z",
        "description": "Base repo",
        "collected_at": "2026-01-01T00:00:00Z",
    }
    delta_record = {
        **base_record,
        "repo_id": "org/new-delta",
        "url": "https://github.com/org/new-delta",
        "primary_language": "Rust",
        "era_cohort": "2023_2026",
        "stratum_language": "rust",
        "stargazer_count": 42,
    }

    _ = build_corpus.write_outputs(base_dir, [base_record], 0, 1, "2026-01-01T00:00:00Z")
    _ = build_corpus.write_outputs(delta_dir, [delta_record], 0, 1, "2026-12-25T00:00:00Z")
    _ = merge_warehouse_delta.merge_warehouse_delta(base_dir, delta_dir, out_dir)

    with duckdb.connect() as conn:
        rows = conn.execute(
            f"SELECT repo_id, primary_language, era_cohort, stargazer_count "
            f"FROM '{(out_dir / 'repos_metadata.parquet').as_posix()}' ORDER BY repo_id"
        ).fetchall()

    assert rows == [
        ("org/base-1", "Python", "pre_2018", 500),
        ("org/new-delta", "Rust", "2023_2026", 42),
    ]

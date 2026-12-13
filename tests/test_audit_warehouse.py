"""Unit tests for sharding in run_batch.py and scripts/audit_warehouse.py."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import cast

import duckdb
import pytest

from scripts import audit_warehouse, run_batch


def test_shard_jobs_partitions_300_disjointly() -> None:
    jobs = [run_batch.RepoJob(repo_id=f"org/r-{i}", url=f"https://example.com/{i}", spdx_id="MIT") for i in range(300)]
    seen: list[str] = []
    for shard_idx in range(10):
        shard = run_batch.shard_jobs(jobs, shard_index=shard_idx, num_shards=10)
        assert len(shard) == 30
        seen.extend(j.repo_id for j in shard)

    assert len(seen) == 300
    assert len(set(seen)) == 300

    with pytest.raises(ValueError):
        _ = run_batch.shard_jobs(jobs, shard_index=10, num_shards=10)


def _seed_runs_db(db_path: Path, completed: int, failed: int) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        _ = conn.execute(
            """
            CREATE TABLE repo_runs (
                repo_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                duration_sec REAL,
                error_msg TEXT,
                last_snapshot TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )
        rows: list[tuple[str, str, float, str | None, str | None, str]] = []
        for idx in range(completed):
            rows.append((f"org/ok-{idx}", "completed", 12.5, None, "2025-12", "2026-01-01T00:00:00Z"))
        for idx in range(failed):
            err = "Timed out after 900s" if idx % 2 == 0 else "git clone failed: 404"
            rows.append((f"org/fail-{idx}", "failed", 900.0, err, None, "2026-01-01T00:00:00Z"))
        _ = conn.executemany("INSERT INTO repo_runs VALUES (?, ?, ?, ?, ?, ?)", rows)


def test_audit_warehouse_gate_and_report(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    _seed_runs_db(warehouse_dir / "runs.db", completed=285, failed=15)

    with duckdb.connect() as duck:
        _ = duck.execute(
            f"""
            COPY (
                SELECT 'org/ok-0' AS repo_id, '2025-01' AS snapshot_date, 5 AS commits_in_month,
                       2 AS unique_authors_in_month, 100::BIGINT AS lines_added_in_month,
                       10::BIGINT AS lines_deleted_in_month, 450 AS files_changed_from_prev,
                       450 AS max_single_commit_files, TRUE AS is_bulk_event_suspected, 0 AS bot_commits_in_month
            ) TO '{(warehouse_dir / "snapshot_activity.parquet").as_posix()}' (FORMAT PARQUET)
            """
        )
        _ = duck.execute(
            f"""
            COPY (
                SELECT 'org/ok-0' AS repo_id, '2025-01' AS snapshot_date, 'abc' AS commit_hash,
                       1736899200::BIGINT AS commit_timestamp, 'source' AS file_category,
                       'python' AS language, 2025 AS author_year, 1000::BIGINT AS line_count, 10 AS file_count
            ) TO '{(warehouse_dir / "snapshots.parquet").as_posix()}' (FORMAT PARQUET)
            """
        )

    summary = audit_warehouse.run_audit(warehouse_dir=warehouse_dir)
    assert summary.passed_gate is True
    assert summary.total_repos == 300
    assert summary.completed_repos == 285
    assert summary.bulk_spikes == [("org/ok-0", "2025-01", 450, 5)]
    assert summary.failures[0][1] in {"timeout", "clone_error"}

    report = audit_warehouse.format_markdown_report(summary)
    assert "**PASS**" in report
    assert "org/ok-0" in report

    # 284/300 = 94.67% must fail the >= 95% gate
    fail_dir = tmp_path / "warehouse_fail"
    _seed_runs_db(fail_dir / "runs.db", completed=284, failed=16)
    fail_summary = audit_warehouse.run_audit(warehouse_dir=fail_dir)
    assert fail_summary.passed_gate is False


def test_merge_shard_dbs(tmp_path: Path) -> None:
    s0 = tmp_path / "s0.db"
    s1 = tmp_path / "s1.db"
    _seed_runs_db(s0, completed=2, failed=0)
    with sqlite3.connect(s1) as conn:
        _ = conn.execute(
            """
            CREATE TABLE repo_runs (
                repo_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                duration_sec REAL,
                error_msg TEXT,
                last_snapshot TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )
        _ = conn.execute("INSERT INTO repo_runs VALUES ('org/s1', 'completed', 5.0, NULL, '2025-12', '2026-01-01')")

    merged = tmp_path / "merged.db"
    audit_warehouse.merge_shard_dbs([s0, s1], merged)
    with sqlite3.connect(merged) as conn:
        cnt = cast(tuple[int] | None, conn.execute("SELECT COUNT(*) FROM repo_runs").fetchone())
    assert cnt is not None and cnt[0] == 3


def test_merge_shard_dbs_lattice_order_invariance(tmp_path: Path) -> None:
    s_active = tmp_path / "shard_active.db"
    s_stale = tmp_path / "shard_stale.db"
    ddl = """
        CREATE TABLE repo_runs (
            repo_id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            duration_sec REAL,
            error_msg TEXT,
            last_snapshot TEXT,
            updated_at TEXT NOT NULL
        )
    """
    with sqlite3.connect(s_active) as conn:
        _ = conn.execute(ddl)
        _ = conn.execute("INSERT INTO repo_runs VALUES ('org/done', 'completed', 120.0, NULL, '2026-12', '2026-01-02')")
        _ = conn.execute(
            "INSERT INTO repo_runs VALUES ('org/timedout', 'failed', 2399.5, 'Timed out', '2022-05', '2026-01-02')"
        )
    with sqlite3.connect(s_stale) as conn:
        _ = conn.execute(ddl)
        _ = conn.execute("INSERT INTO repo_runs VALUES ('org/done', 'failed', 10.0, 'old', NULL, '2026-01-01')")
        _ = conn.execute("INSERT INTO repo_runs VALUES ('org/timedout', 'pending', 899.0, NULL, NULL, '2026-01-03')")

    for idx, order in enumerate(([s_active, s_stale], [s_stale, s_active])):
        merged = tmp_path / f"merged_{idx}.db"
        audit_warehouse.merge_shard_dbs(order, merged)
        with sqlite3.connect(merged) as conn:
            rows = dict(
                cast(
                    list[tuple[str, str]],
                    conn.execute("SELECT repo_id, status FROM repo_runs").fetchall(),
                )
            )
            dur = cast(
                tuple[float] | None,
                conn.execute("SELECT duration_sec FROM repo_runs WHERE repo_id = 'org/timedout'").fetchone(),
            )
        assert rows == {"org/done": "completed", "org/timedout": "failed"}
        assert dur is not None and dur[0] == 2399.5

"""Tests for fixed base_sample freezing, zero-drift filtering, attrition audit, and refresh mode."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import duckdb

from scripts import analyze_entropy, audit_warehouse, freeze_base_sample, run_batch


def _write_synthetic_warehouse(wh_dir: Path, include_extra: bool) -> None:
    wh_dir.mkdir(parents=True, exist_ok=True)
    repos = [
        {"repo_id": "org/base-a", "url": "https://example.com/a", "spdx_id": "MIT"},
        {"repo_id": "org/base-b", "url": "https://example.com/b", "spdx_id": "MIT"},
    ]
    if include_extra:
        repos.extend(
            [
                {"repo_id": "org/extra-c", "url": "https://example.com/c", "spdx_id": "MIT"},
                {"repo_id": "org/extra-d", "url": "https://example.com/d", "spdx_id": "MIT"},
            ]
        )

    _ = (wh_dir / "corpus_manifest.json").write_text(
        json.dumps({"strata_counts": {"python:2019_2022": len(repos)}, "repos": repos}),
        encoding="utf-8",
    )

    with sqlite3.connect(wh_dir / "runs.db") as conn:
        _ = conn.execute(
            "CREATE TABLE repo_runs (repo_id TEXT PRIMARY KEY, status TEXT NOT NULL, "
            "duration_sec REAL, error_msg TEXT, last_snapshot TEXT, updated_at TEXT NOT NULL)"
        )
        for repo in repos:
            _ = conn.execute(
                "INSERT INTO repo_runs VALUES (?, 'completed', 1.0, NULL, '2025-12', '2026-01-01T00:00:00Z')",
                (repo["repo_id"],),
            )

    rows = [
        ("org/base-a", "2020-01", "source", "python", 2020, 1000, 5),
        ("org/base-a", "2021-01", "source", "python", 2020, 500, 5),
        ("org/base-b", "2024-01", "source", "rust", 2024, 800, 4),
        ("org/base-b", "2025-01", "source", "rust", 2024, 400, 4),
    ]
    if include_extra:
        rows.extend(
            [
                ("org/extra-c", "2024-01", "source", "go", 2024, 5000, 20),
                ("org/extra-c", "2025-01", "source", "go", 2024, 100, 2),
                ("org/extra-d", "2024-01", "source", "python", 2024, 4000, 10),
                ("org/extra-d", "2025-01", "source", "python", 2024, 400, 2),
            ]
        )

    with duckdb.connect() as conn:
        _ = conn.execute(
            "CREATE TABLE snaps (repo_id VARCHAR, snapshot_date VARCHAR, file_category VARCHAR, "
            "language VARCHAR, author_year INTEGER, line_count BIGINT, file_count INTEGER)"
        )
        _ = conn.executemany("INSERT INTO snaps VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        _ = conn.execute(f"COPY snaps TO '{(wh_dir / 'snapshots.parquet').as_posix()}' (FORMAT PARQUET)")

        _ = conn.execute(
            "CREATE TABLE act (repo_id VARCHAR, snapshot_date VARCHAR, commits_in_month INTEGER, "
            "unique_authors_in_month INTEGER, lines_added_in_month BIGINT, lines_deleted_in_month BIGINT, "
            "files_changed_from_prev INTEGER, max_single_commit_files INTEGER, "
            "is_bulk_event_suspected BOOLEAN, bot_commits_in_month INTEGER)"
        )
        for repo_id, snap_date, *_ in rows:
            _ = conn.execute(
                "INSERT INTO act VALUES (?, ?, 5, 2, 100, 20, 3, 2, FALSE, 0)",
                (repo_id, snap_date),
            )
        _ = conn.execute(f"COPY act TO '{(wh_dir / 'snapshot_activity.parquet').as_posix()}' (FORMAT PARQUET)")


def test_base_sample_zero_drift_when_warehouse_expands(tmp_path: Path) -> None:
    base_wh = tmp_path / "base_wh"
    expanded_wh = tmp_path / "expanded_wh"
    _write_synthetic_warehouse(base_wh, include_extra=False)
    _write_synthetic_warehouse(expanded_wh, include_extra=True)

    sample_path = tmp_path / "samples" / "base_sample.json"
    frozen = freeze_base_sample.freeze_base_sample(warehouse_dir=base_wh, output_path=sample_path)
    assert frozen["total_repos"] == 2
    assert frozen["non_empty_snapshot_repos"] == 2

    res_base = analyze_entropy.analyze_entropy(
        warehouse_dir=base_wh,
        output_path=tmp_path / "out_base.json",
    )
    res_filtered = analyze_entropy.analyze_entropy(
        warehouse_dir=expanded_wh,
        output_path=tmp_path / "out_filtered.json",
        base_sample_path=sample_path,
    )
    assert res_filtered["overall_source"] == res_base["overall_source"]
    assert res_filtered["by_language"] == res_base["by_language"]
    assert res_filtered["by_category"] == res_base["by_category"]
    assert res_filtered["effective_age_timeseries"] == res_base["effective_age_timeseries"]


def test_audit_detects_base_sample_attrition(tmp_path: Path) -> None:
    wh = tmp_path / "wh"
    _write_synthetic_warehouse(wh, include_extra=False)
    sample_path = tmp_path / "base_sample.json"
    _ = freeze_base_sample.freeze_base_sample(warehouse_dir=wh, output_path=sample_path)

    with sqlite3.connect(wh / "runs.db") as conn:
        _ = conn.execute("DELETE FROM repo_runs WHERE repo_id = 'org/base-b'")

    summary = audit_warehouse.run_audit(warehouse_dir=wh, base_sample_path=sample_path)
    assert summary.base_sample is not None
    assert summary.base_sample.missing_repos == 1
    assert summary.base_sample.attrition_repos == ["org/base-b"]
    md = audit_warehouse.format_markdown_report(summary)
    assert "## Base Sample Integrity" in md
    assert "`org/base-b`" in md


def test_refresh_completed_requeues_completed_jobs(tmp_path: Path) -> None:
    db_path = tmp_path / "runs.db"
    jobs = [
        run_batch.RepoJob(repo_id="org/a", url="https://example.com/a", spdx_id="MIT"),
        run_batch.RepoJob(repo_id="org/b", url="https://example.com/b", spdx_id="MIT"),
    ]
    pending_initial = run_batch.init_runs_db(db_path, jobs, retry_failed=False)
    assert len(pending_initial) == 2

    run_batch.update_run_status(db_path, run_batch.RepoResult("org/a", "completed", 1.5, None, "2026-11"))
    run_batch.update_run_status(db_path, run_batch.RepoResult("org/b", "failed", 2.0, "timeout", None))

    pending_skip = run_batch.init_runs_db(db_path, jobs, retry_failed=False, refresh_completed=False)
    assert pending_skip == []

    pending_refresh = run_batch.init_runs_db(db_path, jobs, retry_failed=False, refresh_completed=True)
    assert [j.repo_id for j in pending_refresh] == ["org/a"]


def test_resolve_base_sample_path() -> None:
    assert freeze_base_sample.resolve_base_sample_path("none", default_if_exists=True) is None
    assert freeze_base_sample.resolve_base_sample_path("NONE", default_if_exists=True) is None
    assert freeze_base_sample.resolve_base_sample_path("custom/sample.json") == Path("custom/sample.json")

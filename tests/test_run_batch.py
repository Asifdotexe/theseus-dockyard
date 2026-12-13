"""End-to-end and fault-injection tests for scripts/run_batch.py."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path
from typing import cast

import pytest
import zstandard as zstd

from scripts import run_batch


def _init_sample_repo(repo_dir: Path, name: str) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _ = subprocess.run(["git", "init", str(repo_dir)], check=True, capture_output=True)
    _ = subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test"], check=True, capture_output=True)
    _ = subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
    )
    (repo_dir / "src").mkdir(exist_ok=True)
    _ = (repo_dir / "src" / "main.rs").write_text(f"fn {name}() {{}}\n", encoding="utf-8")
    _ = (repo_dir / "LICENSE").write_text("MIT License\nPermission is hereby granted, free of charge", encoding="utf-8")
    _ = subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, capture_output=True)
    _ = subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", "init"],
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_DATE": "2025-01-15T00:00:00Z",
            "GIT_COMMITTER_DATE": "2025-01-15T00:00:00Z",
            "PATH": os.environ["PATH"],
        },
    )


def test_10_repo_crash_resume_and_zstd_state(tmp_path: Path) -> None:
    engine_bin = run_batch.default_engine_path().resolve()
    if not engine_bin.exists():
        pytest.skip(f"Release binary not built at {engine_bin}")

    remotes_dir = tmp_path / "remotes"
    repos_payload: list[dict[str, str]] = []
    for idx in range(10):
        repo_dir = remotes_dir / f"repo_{idx}"
        _init_sample_repo(repo_dir, f"fn_{idx}")
        repos_payload.append({"repo_id": f"org/repo-{idx}", "url": str(repo_dir), "spdx_id": "MIT"})

    manifest_path = tmp_path / "corpus_manifest.json"
    _ = manifest_path.write_text(json.dumps({"repos": repos_payload}), encoding="utf-8")

    warehouse_dir = tmp_path / "warehouse"
    scratch_dir = tmp_path / "scratch"

    # Phase 1: run first 5 repos
    completed_1, failed_1 = run_batch.run_batch(
        manifest_path=manifest_path,
        output_dir=warehouse_dir,
        scratch_dir=scratch_dir,
        engine_bin=engine_bin,
        workers=2,
        threads_per_worker=1,
        limit=5,
    )
    assert (completed_1, failed_1) == (5, 0)
    assert not scratch_dir.exists() or not any(scratch_dir.iterdir())

    db_path = warehouse_dir / "runs.db"
    with sqlite3.connect(db_path) as conn:
        first_five_times = dict(
            cast(
                list[tuple[str, str]],
                conn.execute("SELECT repo_id, updated_at FROM repo_runs ORDER BY repo_id").fetchall(),
            )
        )
        # Simulate mid-flight crash on repo-5 with leftover scratch dir
        _ = conn.execute(
            """
            INSERT INTO repo_runs (repo_id, status, updated_at)
            VALUES ('org/repo-5', 'running', '2025-01-01T00:00:00Z')
            """
        )
    (scratch_dir / "org__repo-5.git").mkdir(parents=True)

    # Phase 2: resume full 10-repo batch; first 5 must not be re-run
    completed_2, failed_2 = run_batch.run_batch(
        manifest_path=manifest_path,
        output_dir=warehouse_dir,
        scratch_dir=scratch_dir,
        engine_bin=engine_bin,
        workers=2,
        threads_per_worker=1,
    )
    assert (completed_2, failed_2) == (5, 0)
    assert not scratch_dir.exists() or not any(scratch_dir.iterdir())

    with sqlite3.connect(db_path) as conn:
        rows = cast(
            list[tuple[str, str, str]],
            conn.execute("SELECT repo_id, status, updated_at FROM repo_runs ORDER BY repo_id").fetchall(),
        )
    assert len(rows) == 10
    assert all(status == "completed" for _, status, _ in rows)
    for repo_id, _, updated_at in rows:
        if repo_id in first_five_times:
            assert updated_at == first_five_times[repo_id]

    # Verify compressed .json.zst state decompresses cleanly
    zst_path = warehouse_dir / "state" / "org__repo-0_state.json.zst"
    assert zst_path.exists()
    raw_state = zstd.ZstdDecompressor().decompress(zst_path.read_bytes())
    parsed_state = cast(dict[str, object], json.loads(raw_state.decode("utf-8")))
    assert "commit_hash" in parsed_state and "file_compositions" in parsed_state
    assert (warehouse_dir / "raw" / "org__repo-9_history.jsonl").exists()
    assert (warehouse_dir / "raw" / "org__repo-9_fossils.json").exists()


def test_timeout_and_failure_cleanup_scratch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scratch_dir = tmp_path / "scratch"
    raw_dir = tmp_path / "raw"
    state_dir = tmp_path / "state"
    job = run_batch.RepoJob(repo_id="org/bad", url=str(tmp_path / "nonexistent"), spdx_id="MIT")

    res_fail = run_batch.process_single_repo(job, scratch_dir, raw_dir, state_dir, Path("engine"), 1, 30)
    assert res_fail.status == "failed"
    assert not (scratch_dir / "org__bad.git").exists()

    def raise_timeout(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd="git", timeout=1)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    res_timeout = run_batch.process_single_repo(job, scratch_dir, raw_dir, state_dir, Path("engine"), 1, 1)
    assert res_timeout.status == "failed"
    assert res_timeout.error_msg is not None and "Timed out" in res_timeout.error_msg
    assert not (scratch_dir / "org__bad.git").exists()

    def clone_ok_then_engine_timeout(*args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        cmd = cast(list[str], args[0])
        if cmd[0] == "git":
            Path(cmd[-1]).mkdir(parents=True, exist_ok=True)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        state_idx = cmd.index("--state") + 1
        _ = Path(cmd[state_idx]).write_text('{"commit_hash":"abc","file_compositions":{}}', encoding="utf-8")
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=1)

    monkeypatch.setattr(subprocess, "run", clone_ok_then_engine_timeout)
    res_engine_timeout = run_batch.process_single_repo(job, scratch_dir, raw_dir, state_dir, Path("engine"), 1, 1)
    assert res_engine_timeout.status == "failed"
    assert (state_dir / "org__bad_state.json.zst").exists()
    assert not (scratch_dir / "org__bad_state.json").exists()
    assert not (scratch_dir / "org__bad.git").exists()


def test_init_runs_db_scopes_resets_to_shard_jobs(tmp_path: Path) -> None:
    db_path = tmp_path / "runs.db"
    job_a = run_batch.RepoJob(repo_id="org/a", url="https://example.com/a", spdx_id="MIT")
    job_b = run_batch.RepoJob(repo_id="org/b", url="https://example.com/b", spdx_id="MIT")

    _ = run_batch.init_runs_db(db_path, [job_a, job_b], retry_failed=False)
    run_batch.update_run_status(db_path, run_batch.RepoResult("org/a", "failed", 100.0, "timeout", "2020-01"))
    run_batch.update_run_status(db_path, run_batch.RepoResult("org/b", "failed", 2399.0, "timeout", "2022-05"))

    # Shard running only job_a with retry_failed=True must NOT reset org/b
    pending = run_batch.init_runs_db(db_path, [job_a], retry_failed=True)
    assert [j.repo_id for j in pending] == ["org/a"]
    with sqlite3.connect(db_path) as conn:
        statuses = dict(
            cast(
                list[tuple[str, str]],
                conn.execute("SELECT repo_id, status FROM repo_runs").fetchall(),
            )
        )
    assert statuses == {"org/a": "pending", "org/b": "failed"}


def test_max_batch_seconds_stops_scheduling_and_preserves_pending(tmp_path: Path) -> None:
    engine_bin = run_batch.default_engine_path().resolve()
    if not engine_bin.exists():
        pytest.skip(f"Release binary not built at {engine_bin}")

    manifest_path = tmp_path / "corpus_manifest.json"
    _ = manifest_path.write_text(
        json.dumps(
            {
                "repos": [
                    {"repo_id": "org/a", "url": "https://example.com/a", "spdx_id": "MIT"},
                    {"repo_id": "org/b", "url": "https://example.com/b", "spdx_id": "MIT"},
                ]
            }
        ),
        encoding="utf-8",
    )
    warehouse_dir = tmp_path / "warehouse"
    db_path = warehouse_dir / "runs.db"
    job_a = run_batch.RepoJob("org/a", "https://example.com/a", "MIT")
    job_b = run_batch.RepoJob("org/b", "https://example.com/b", "MIT")
    _ = run_batch.init_runs_db(db_path, [job_a, job_b], retry_failed=False)
    run_batch.update_run_status(db_path, run_batch.RepoResult("org/a", "completed", 5.0, None, "2026-12"))

    completed, failed = run_batch.run_batch(
        manifest_path=manifest_path,
        output_dir=warehouse_dir,
        scratch_dir=tmp_path / "scratch",
        engine_bin=engine_bin,
        workers=1,
        threads_per_worker=1,
        max_batch_seconds=0,
    )
    assert (completed, failed) == (0, 0)
    with sqlite3.connect(db_path) as conn:
        statuses = dict(
            cast(
                list[tuple[str, str]],
                conn.execute("SELECT repo_id, status FROM repo_runs").fetchall(),
            )
        )
    assert statuses == {"org/a": "completed", "org/b": "pending"}

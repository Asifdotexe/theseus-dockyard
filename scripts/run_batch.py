"""Parallel, resumable worker orchestrator for running theseus-engine across the corpus."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

import zstandard as zstd

JsonDict = dict[str, object]

DEFAULT_ENGINE_EXE = "theseus-engine.exe" if os.name == "nt" else "theseus-engine"


@dataclass(frozen=True)
class RepoJob:
    """Work item describing a single repository to clone and analyze."""

    repo_id: str
    url: str
    spdx_id: str


@dataclass(frozen=True)
class RepoResult:
    """Outcome returned by a worker process after running a repository job."""

    repo_id: str
    status: str
    duration_sec: float
    error_msg: str | None
    last_snapshot: str | None


def repo_slug(repo_id: str) -> str:
    """Convert ``owner/name`` into a filesystem-safe slug.

    :param repo_id: Canonical repository identifier.
    """
    return repo_id.replace("/", "__").replace("\\", "__")


def default_engine_path() -> Path:
    """Return the default path to the compiled ``theseus-engine`` release binary."""
    return Path("engine/target/release") / DEFAULT_ENGINE_EXE


def _as_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def load_manifest_jobs(manifest_path: Path, limit: int | None = None) -> list[RepoJob]:
    """Load repository jobs from ``corpus_manifest.json``.

    :param manifest_path: Path to the corpus manifest JSON file.
    :param limit: Optional maximum number of repositories to return.
    """
    payload = cast(JsonDict, json.loads(manifest_path.read_text(encoding="utf-8")))
    raw_repos = payload.get("repos")
    if not isinstance(raw_repos, list):
        raise ValueError(f"Manifest {manifest_path} missing 'repos' list")

    jobs: list[RepoJob] = []
    for raw_item in cast(list[object], raw_repos):
        if not isinstance(raw_item, dict):
            continue
        item = cast(JsonDict, raw_item)
        repo_id = _as_str(item.get("repo_id"))
        url = _as_str(item.get("url"))
        if not repo_id or not url:
            continue
        jobs.append(RepoJob(repo_id=repo_id, url=url, spdx_id=_as_str(item.get("spdx_id"))))
        if limit is not None and len(jobs) >= limit:
            break
    return jobs


def init_runs_db(
    db_path: Path,
    jobs: list[RepoJob],
    retry_failed: bool,
    refresh_completed: bool = False,
) -> list[RepoJob]:
    """Initialize SQLite checkpoint DB, recover interrupted runs, and return pending jobs.

    :param db_path: Path to ``warehouse/runs.db``.
    :param jobs: Full list of manifest repository jobs.
    :param retry_failed: When ``True``, reset previously failed jobs to ``pending``.
    :param refresh_completed: When ``True``, reset previously completed jobs to ``pending`` for incremental updates.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as connection:
        _ = connection.execute(
            """
            CREATE TABLE IF NOT EXISTS repo_runs (
                repo_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                duration_sec REAL,
                error_msg TEXT,
                last_snapshot TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )
        _ = connection.executemany(
            """
            INSERT OR IGNORE INTO repo_runs (repo_id, status, duration_sec, error_msg, last_snapshot, updated_at)
            VALUES (?, 'pending', NULL, NULL, NULL, ?)
            """,
            [(job.repo_id, now_iso) for job in jobs],
        )
        if not jobs:
            return []

        job_ids = [job.repo_id for job in jobs]
        placeholders = ", ".join("?" for _ in job_ids)
        # Crash recovery: scope resets strictly to this shard's jobs so other shards' rows stay intact
        _ = connection.execute(
            f"UPDATE repo_runs SET status = 'pending', updated_at = ? "
            f"WHERE repo_id IN ({placeholders}) AND status IN ('cloning', 'running')",
            [now_iso, *job_ids],
        )
        if retry_failed:
            _ = connection.execute(
                f"UPDATE repo_runs SET status = 'pending', error_msg = NULL, updated_at = ? "
                f"WHERE repo_id IN ({placeholders}) AND status = 'failed'",
                [now_iso, *job_ids],
            )
        if refresh_completed:
            _ = connection.execute(
                f"UPDATE repo_runs SET status = 'pending', updated_at = ? "
                f"WHERE repo_id IN ({placeholders}) AND status = 'completed'",
                [now_iso, *job_ids],
            )
        rows = cast(
            list[tuple[str]],
            connection.execute(
                f"SELECT repo_id FROM repo_runs WHERE repo_id IN ({placeholders}) AND status = 'pending'",
                job_ids,
            ).fetchall(),
        )

    pending_ids = {row[0] for row in rows}
    return [job for job in jobs if job.repo_id in pending_ids]


def update_run_status(db_path: Path, result: RepoResult) -> None:
    """Persist a completed or failed repository run result to SQLite.

    :param db_path: Path to ``warehouse/runs.db``.
    :param result: Completed or failed ``RepoResult`` from a worker.
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as connection:
        _ = connection.execute(
            """
            UPDATE repo_runs
            SET status = ?, duration_sec = ?, error_msg = ?, last_snapshot = ?, updated_at = ?
            WHERE repo_id = ?
            """,
            (result.status, result.duration_sec, result.error_msg, result.last_snapshot, now_iso, result.repo_id),
        )


def mark_in_progress(db_path: Path, repo_id: str, status: str) -> None:
    """Mark a repository as ``running`` in SQLite before dispatching to a worker.

    :param db_path: Path to ``warehouse/runs.db``.
    :param repo_id: Canonical repository identifier.
    :param status: New status string (for example ``"running"``).
    """
    now_iso = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(db_path) as connection:
        _ = connection.execute(
            "UPDATE repo_runs SET status = ?, updated_at = ? WHERE repo_id = ?",
            (status, now_iso, repo_id),
        )


def decompress_zst_to_file(zst_path: Path, dest_path: Path) -> None:
    """Decompress a ``.json.zst`` state archive to ``dest_path``.

    :param zst_path: Compressed ``.json.zst`` source path.
    :param dest_path: Uncompressed JSON destination path.
    """
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    decompressor = zstd.ZstdDecompressor()
    with zst_path.open("rb") as src, dest_path.open("wb") as dst:
        _ = decompressor.copy_stream(src, dst)


def compress_file_to_zst(src_path: Path, zst_path: Path) -> None:
    """Compress a JSON state file into a ``.json.zst`` archive.

    :param src_path: Uncompressed JSON source path.
    :param zst_path: Compressed ``.json.zst`` destination path.
    """
    zst_path.parent.mkdir(parents=True, exist_ok=True)
    compressor = zstd.ZstdCompressor(level=3)
    src_size = src_path.stat().st_size
    with src_path.open("rb") as src, zst_path.open("wb") as dst:
        _ = compressor.copy_stream(src, dst, size=src_size)


def _read_last_snapshot_date(history_jsonl: Path) -> str | None:
    if not history_jsonl.exists():
        return None
    last_date: str | None = None
    for raw_line in history_jsonl.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parsed = cast(JsonDict, json.loads(line))
        snapshot_date = parsed.get("snapshot_date")
        if isinstance(snapshot_date, str):
            last_date = snapshot_date
    return last_date


def _handle_remove_readonly(func: Callable[[str], object], path: str, _exc: BaseException) -> None:
    os.chmod(path, stat.S_IWRITE)
    _ = func(path)


def _cleanup_path(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path, onexc=_handle_remove_readonly)
    elif path.exists():
        os.chmod(path, stat.S_IWRITE)
        path.unlink(missing_ok=True)


def process_single_repo(
    job: RepoJob,
    scratch_dir: Path,
    raw_dir: Path,
    state_dir: Path,
    engine_bin: Path,
    threads_per_worker: int,
    timeout_sec: int,
) -> RepoResult:
    """Clone one repo ephemerally, run ``theseus-engine``, compress state, and clean up.

    :param job: Repository job definition.
    :param scratch_dir: Ephemeral scratch directory for bare clones and temp state.
    :param raw_dir: Output directory for per-repo JSONL/JSON files.
    :param state_dir: Output directory for compressed ``.json.zst`` state archives.
    :param engine_bin: Path to compiled ``theseus-engine`` binary.
    :param threads_per_worker: ``RAYON_NUM_THREADS`` value passed to ``theseus-engine``.
    :param timeout_sec: Maximum seconds allowed across clone + engine execution.
    """
    start_time = time.monotonic()
    slug = repo_slug(job.repo_id)
    clone_dir = scratch_dir / f"{slug}.git"
    temp_state_path = scratch_dir / f"{slug}_state.json"
    compressed_state_path = state_dir / f"{slug}_state.json.zst"

    history_path = raw_dir / f"{slug}_history.jsonl"
    activity_path = raw_dir / f"{slug}_activity.jsonl"
    deps_path = raw_dir / f"{slug}_deps.jsonl"
    fossils_path = raw_dir / f"{slug}_fossils.json"

    try:
        _cleanup_path(clone_dir)
        _cleanup_path(temp_state_path)
        scratch_dir.mkdir(parents=True, exist_ok=True)
        raw_dir.mkdir(parents=True, exist_ok=True)

        if compressed_state_path.exists():
            decompress_zst_to_file(compressed_state_path, temp_state_path)

        clone_res = subprocess.run(
            ["git", "clone", "--bare", "--single-branch", job.url, str(clone_dir)],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
        if clone_res.returncode != 0:
            err = (clone_res.stderr or clone_res.stdout or "git clone failed").strip()[-500:]
            return RepoResult(job.repo_id, "failed", round(time.monotonic() - start_time, 2), err, None)

        remaining_timeout = max(1, int(timeout_sec - (time.monotonic() - start_time)))
        env = dict(os.environ)
        env["RAYON_NUM_THREADS"] = str(threads_per_worker)

        cmd = [
            str(engine_bin),
            "--repo-path",
            str(clone_dir),
            "--output",
            str(history_path),
            "--activity-output",
            str(activity_path),
            "--deps-output",
            str(deps_path),
            "--fossils",
            str(fossils_path),
            "--state",
            str(temp_state_path),
        ]
        if job.spdx_id and job.spdx_id != "NOASSERTION":
            cmd.extend(["--license", job.spdx_id])

        engine_res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=remaining_timeout)
        if engine_res.returncode != 0:
            err = (engine_res.stderr or engine_res.stdout or "theseus-engine failed").strip()[-500:]
            return RepoResult(job.repo_id, "failed", round(time.monotonic() - start_time, 2), err, None)

        ai_commits_dir = raw_dir / "ai_commits"
        ai_commits_dir.mkdir(parents=True, exist_ok=True)
        ai_telemetry_path = ai_commits_dir / f"{slug}.jsonl"
        telemetry_remaining = max(1, int(timeout_sec - (time.monotonic() - start_time)))
        telemetry_cmd = [
            str(engine_bin),
            "--repo-path",
            str(clone_dir),
            "--commit-telemetry-only",
            "--commit-telemetry-output",
            str(ai_telemetry_path),
        ]
        telemetry_res = subprocess.run(
            telemetry_cmd,
            env=env,
            capture_output=True,
            text=True,
            timeout=telemetry_remaining,
        )
        if telemetry_res.returncode != 0:
            err = (telemetry_res.stderr or telemetry_res.stdout or "commit-telemetry failed").strip()[-500:]
            print(f"[WARN] {job.repo_id} commit-telemetry skipped: {err}", file=sys.stderr)

        last_snapshot = _read_last_snapshot_date(history_path)
        return RepoResult(job.repo_id, "completed", round(time.monotonic() - start_time, 2), None, last_snapshot)
    except subprocess.TimeoutExpired:
        last_snapshot = _read_last_snapshot_date(history_path)
        return RepoResult(
            job.repo_id,
            "failed",
            round(time.monotonic() - start_time, 2),
            f"Timed out after {timeout_sec}s",
            last_snapshot,
        )
    except OSError as os_error:
        return RepoResult(job.repo_id, "failed", round(time.monotonic() - start_time, 2), str(os_error), None)
    finally:
        if temp_state_path.exists() and temp_state_path.stat().st_size > 0:
            compress_file_to_zst(temp_state_path, compressed_state_path)
        _cleanup_path(clone_dir)
        _cleanup_path(temp_state_path)


def shard_jobs(jobs: list[RepoJob], shard_index: int, num_shards: int) -> list[RepoJob]:
    """Return the deterministic slice of jobs assigned to ``shard_index``.

    :param jobs: Full list of repository jobs.
    :param shard_index: Zero-based shard index.
    :param num_shards: Total number of shards.
    """
    if num_shards < 1 or not (0 <= shard_index < num_shards):
        raise ValueError(f"Invalid shard configuration: shard_index={shard_index}, num_shards={num_shards}")
    return [job for idx, job in enumerate(jobs) if idx % num_shards == shard_index]


def run_batch(
    manifest_path: Path | None = None,
    output_dir: Path | None = None,
    scratch_dir: Path | None = None,
    engine_bin: Path | None = None,
    workers: int = 4,
    threads_per_worker: int = 2,
    timeout_sec: int = 900,
    limit: int | None = None,
    retry_failed: bool = False,
    refresh_completed: bool = False,
    shard_index: int = 0,
    num_shards: int = 1,
    max_batch_seconds: int | None = None,
) -> tuple[int, int]:
    """Run ``theseus-engine`` in parallel across pending corpus repositories.

    :param manifest_path: Path to ``corpus_manifest.json``.
    :param output_dir: Root warehouse directory for ``raw/``, ``state/``, and ``runs.db``.
    :param scratch_dir: Ephemeral scratch directory for bare clones.
    :param engine_bin: Path to compiled ``theseus-engine`` binary.
    :param workers: Number of concurrent worker processes.
    :param threads_per_worker: ``RAYON_NUM_THREADS`` per worker process.
    :param timeout_sec: Per-repo timeout in seconds.
    :param limit: Optional cap on number of manifest repos to schedule.
    :param retry_failed: Whether to re-queue previously failed repositories.
    """
    resolved_manifest = manifest_path or Path("warehouse/corpus_manifest.json")
    resolved_output = output_dir or Path("warehouse")
    resolved_scratch = scratch_dir or Path("scratch")
    resolved_engine = (engine_bin or default_engine_path()).resolve()

    if not resolved_engine.exists():
        raise FileNotFoundError(f"theseus-engine binary not found at {resolved_engine}")

    _cleanup_path(resolved_scratch)
    resolved_scratch.mkdir(parents=True, exist_ok=True)

    all_jobs = load_manifest_jobs(resolved_manifest, limit=limit)
    jobs = shard_jobs(all_jobs, shard_index=shard_index, num_shards=num_shards)
    db_path = resolved_output / "runs.db"
    pending_jobs = init_runs_db(
        db_path,
        jobs,
        retry_failed=retry_failed,
        refresh_completed=refresh_completed,
    )
    if not pending_jobs:
        return 0, 0

    raw_dir = resolved_output / "raw"
    state_dir = resolved_output / "state"
    completed_count = 0
    failed_count = 0
    batch_deadline = None if max_batch_seconds is None else time.monotonic() + max_batch_seconds
    job_iter = iter(pending_jobs)
    max_in_flight = max(1, workers)

    with ProcessPoolExecutor(max_workers=workers) as pool:
        future_to_id: dict[Future[RepoResult], str] = {}

        def _submit_next() -> bool:
            if batch_deadline is not None:
                remaining = int(batch_deadline - time.monotonic())
                if remaining <= 0:
                    return False
                effective_timeout = min(timeout_sec, remaining)
            else:
                effective_timeout = timeout_sec
            try:
                job = next(job_iter)
            except StopIteration:
                return False
            mark_in_progress(db_path, job.repo_id, "running")
            future = pool.submit(
                process_single_repo,
                job,
                resolved_scratch,
                raw_dir,
                state_dir,
                resolved_engine,
                threads_per_worker,
                effective_timeout,
            )
            future_to_id[future] = job.repo_id
            return True

        while len(future_to_id) < max_in_flight and _submit_next():
            pass

        while future_to_id:
            done, _ = wait(future_to_id, return_when=FIRST_COMPLETED)
            for future in done:
                repo_id = future_to_id.pop(future)
                try:
                    result = future.result()
                except Exception as worker_err:  # noqa: BLE001
                    result = RepoResult(repo_id, "failed", 0.0, str(worker_err), None)
                update_run_status(db_path, result)
                if result.status == "completed":
                    completed_count += 1
                else:
                    failed_count += 1
            while len(future_to_id) < max_in_flight and _submit_next():
                pass

    _cleanup_path(resolved_scratch)
    return completed_count, failed_count


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the batch orchestrator.

    :param argv: Optional argument list (defaults to ``sys.argv[1:]``).
    """
    parser = argparse.ArgumentParser(description="Run parallel theseus-engine scrapes with SQLite checkpointing.")
    _ = parser.add_argument("--manifest", type=Path, default=Path("warehouse/corpus_manifest.json"))
    _ = parser.add_argument("--output-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument("--scratch-dir", type=Path, default=Path("scratch"))
    _ = parser.add_argument("--engine-bin", type=Path, default=default_engine_path())
    _ = parser.add_argument("--workers", type=int, default=4)
    _ = parser.add_argument("--threads-per-worker", type=int, default=2)
    _ = parser.add_argument("--timeout-sec", type=int, default=900)
    _ = parser.add_argument("--limit", type=int, default=None)
    _ = parser.add_argument("--retry-failed", action="store_true")
    _ = parser.add_argument("--refresh-completed", action="store_true")
    _ = parser.add_argument("--shard-index", type=int, default=0)
    _ = parser.add_argument("--num-shards", type=int, default=1)
    _ = parser.add_argument("--max-batch-seconds", type=int, default=None)
    return parser.parse_args(argv)


def main() -> int:
    """Run the parallel batch orchestrator CLI."""
    args = parse_args()
    try:
        completed, failed = run_batch(
            manifest_path=cast(Path, args.manifest),
            output_dir=cast(Path, args.output_dir),
            scratch_dir=cast(Path, args.scratch_dir),
            engine_bin=cast(Path, args.engine_bin),
            workers=cast(int, args.workers),
            threads_per_worker=cast(int, args.threads_per_worker),
            timeout_sec=cast(int, args.timeout_sec),
            limit=cast(int | None, args.limit),
            retry_failed=bool(cast(object, args.retry_failed)),
            refresh_completed=bool(cast(object, args.refresh_completed)),
            shard_index=cast(int, args.shard_index),
            num_shards=cast(int, args.num_shards),
            max_batch_seconds=cast(int | None, args.max_batch_seconds),
        )
    except (FileNotFoundError, ValueError) as error:
        print(f"[FAIL] Batch run failed: {error}", file=sys.stderr)
        return 1

    print(f"[OK]   Batch finished: {completed} completed, {failed} failed.")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

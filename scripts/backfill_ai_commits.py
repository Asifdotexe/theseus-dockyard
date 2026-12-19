"""Fast zero-blame AI-commit & commit-header backfill orchestrator for base_sample.json."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import Future, ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import duckdb

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import run_batch

JsonDict = dict[str, object]


@dataclass(frozen=True)
class BackfillJob:
    """Repository target for blobless commit-header telemetry."""

    repo_id: str
    url: str


@dataclass(frozen=True)
class BackfillResult:
    """Outcome of scanning a single repository's commit headers."""

    repo_id: str
    status: str
    duration_sec: float
    months_written: int
    error_msg: str | None


def load_base_sample_jobs(
    base_sample_path: Path,
    *,
    limit: int | None = None,
    shard_index: int = 0,
    num_shards: int = 1,
) -> list[BackfillJob]:
    """Load and optionally shard repositories from ``samples/base_sample.json``."""
    payload = cast(JsonDict, json.loads(base_sample_path.read_text(encoding="utf-8")))
    raw_repos = payload.get("repos")
    if not isinstance(raw_repos, list):
        raise ValueError(f"Invalid base_sample.json (missing 'repos' list): {base_sample_path}")

    jobs: list[BackfillJob] = []
    for item in raw_repos:
        if isinstance(item, dict):
            rid = str(item.get("repo_id", "")).strip()
            url = str(item.get("url", "")).strip() or f"https://github.com/{rid}.git"
        else:
            rid = str(item).strip()
            url = f"https://github.com/{rid}.git"
        if rid:
            jobs.append(BackfillJob(repo_id=rid, url=url))

    if num_shards > 1:
        jobs = [job for idx, job in enumerate(jobs) if idx % num_shards == shard_index]
    if limit is not None and limit >= 0:
        jobs = jobs[:limit]
    return jobs


def _repo_slug(repo_id: str) -> str:
    return repo_id.replace("/", "__").replace("\\", "__")


def scan_single_repo(
    job: BackfillJob,
    scratch_dir: Path,
    raw_ai_dir: Path,
    engine_bin: Path,
    timeout_sec: int = 180,
) -> BackfillResult:
    """Blobless-clone one repo, run ``theseus-engine --commit-telemetry-only``, and delete clone."""
    start = time.monotonic()
    slug = _repo_slug(job.repo_id)
    clone_dir = scratch_dir / f"{slug}.git"
    out_jsonl = raw_ai_dir / f"{slug}.jsonl"

    if clone_dir.exists():
        shutil.rmtree(clone_dir, ignore_errors=True)

    try:
        clone_cmd = [
            "git",
            "clone",
            "--bare",
            "--filter=blob:none",
            "--single-branch",
            job.url,
            str(clone_dir),
        ]
        clone_res = subprocess.run(
            clone_cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        if clone_res.returncode != 0:
            return BackfillResult(
                repo_id=job.repo_id,
                status="failed",
                duration_sec=round(time.monotonic() - start, 3),
                months_written=0,
                error_msg=f"git clone failed: {clone_res.stderr.strip()[:240]}",
            )

        remaining = max(10, int(timeout_sec - (time.monotonic() - start)))
        eng_cmd = [
            str(engine_bin),
            "--repo-path",
            str(clone_dir),
            "--commit-telemetry-only",
            "--commit-telemetry-output",
            str(out_jsonl),
        ]
        eng_res = subprocess.run(eng_cmd, capture_output=True, text=True, timeout=remaining)
        if eng_res.returncode != 0:
            return BackfillResult(
                repo_id=job.repo_id,
                status="failed",
                duration_sec=round(time.monotonic() - start, 3),
                months_written=0,
                error_msg=f"engine failed: {eng_res.stderr.strip()[:240]}",
            )

        months = (
            len([ln for ln in out_jsonl.read_text(encoding="utf-8").splitlines() if ln.strip()])
            if out_jsonl.exists()
            else 0
        )
        return BackfillResult(
            repo_id=job.repo_id,
            status="completed",
            duration_sec=round(time.monotonic() - start, 3),
            months_written=months,
            error_msg=None,
        )
    except subprocess.TimeoutExpired:
        return BackfillResult(
            repo_id=job.repo_id,
            status="failed",
            duration_sec=round(time.monotonic() - start, 3),
            months_written=0,
            error_msg=f"Timed out after {timeout_sec}s",
        )
    finally:
        if clone_dir.exists():
            shutil.rmtree(clone_dir, ignore_errors=True)


def consolidate_ai_commits_parquet(raw_ai_dir: Path, out_parquet: Path) -> int:
    """Consolidate per-repo commit-telemetry JSONL files into Zstd ``ai_commits.parquet``."""
    jsonl_files = sorted(raw_ai_dir.glob("*.jsonl"))
    out_parquet.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as conn:
        _ = conn.execute(
            """
            CREATE TABLE ai_commits (
                repo_id VARCHAR,
                snapshot_date VARCHAR,
                total_commits INTEGER,
                ai_commits_in_month INTEGER,
                ai_coauthored_commits INTEGER,
                ai_bot_commits INTEGER,
                ai_agent_json VARCHAR,
                human_coauthored_commits INTEGER,
                revert_commits_in_month INTEGER,
                conventional_commits_in_month INTEGER,
                feat_commits_in_month INTEGER,
                fix_commits_in_month INTEGER,
                refactor_commits_in_month INTEGER,
                test_commits_in_month INTEGER,
                pr_linked_commits_in_month INTEGER,
                issue_closing_commits_in_month INTEGER,
                merge_commits_in_month INTEGER,
                squash_commits_in_month INTEGER,
                committer_differs_from_author INTEGER,
                signed_commits_in_month INTEGER,
                weekend_commits_in_month INTEGER,
                late_night_commits_in_month INTEGER,
                burst_commits_in_month INTEGER,
                active_coding_days_in_month INTEGER,
                avg_commit_msg_chars DOUBLE
            )
            """
        )
        batch_rows: list[tuple[object, ...]] = []
        for path in jsonl_files:
            repo_id = path.stem.replace("__", "/")
            for raw_line in path.read_text(encoding="utf-8").splitlines():
                if not raw_line.strip():
                    continue
                rec = cast(JsonDict, json.loads(raw_line))
                batch_rows.append(
                    (
                        repo_id,
                        rec["snapshot_date"],
                        rec["total_commits"],
                        rec["ai_commits_in_month"],
                        rec["ai_coauthored_commits"],
                        rec["ai_bot_commits"],
                        rec["ai_agent_json"],
                        rec["human_coauthored_commits"],
                        rec["revert_commits_in_month"],
                        rec["conventional_commits_in_month"],
                        rec["feat_commits_in_month"],
                        rec["fix_commits_in_month"],
                        rec["refactor_commits_in_month"],
                        rec["test_commits_in_month"],
                        rec["pr_linked_commits_in_month"],
                        rec["issue_closing_commits_in_month"],
                        rec["merge_commits_in_month"],
                        rec["squash_commits_in_month"],
                        rec["committer_differs_from_author"],
                        rec["signed_commits_in_month"],
                        rec["weekend_commits_in_month"],
                        rec["late_night_commits_in_month"],
                        rec["burst_commits_in_month"],
                        rec["active_coding_days_in_month"],
                        rec["avg_commit_msg_chars"],
                    )
                )
        if batch_rows:
            _ = conn.executemany(
                "INSERT INTO ai_commits VALUES (" + ", ".join(["?"] * 25) + ")",
                batch_rows,
            )
        _ = conn.execute(f"COPY ai_commits TO '{out_parquet.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")
        return len(batch_rows)


def backfill_ai_commits(
    *,
    base_sample_path: Path = Path("samples/base_sample.json"),
    warehouse_dir: Path = Path("warehouse"),
    scratch_dir: Path = Path("scratch_ai"),
    engine_bin: Path | None = None,
    workers: int = 8,
    timeout_sec: int = 180,
    limit: int | None = None,
    shard_index: int = 0,
    num_shards: int = 1,
    resume: bool = True,
) -> tuple[int, int, int]:
    """Run parallel blobless AI-commit backfill and build ``warehouse/ai_commits.parquet``."""
    resolved_engine = (engine_bin or run_batch.default_engine_path()).resolve()
    if not resolved_engine.exists():
        raise FileNotFoundError(f"theseus-engine binary not found at {resolved_engine}")

    raw_ai_dir = warehouse_dir / "raw_ai_commits"
    raw_ai_dir.mkdir(parents=True, exist_ok=True)
    scratch_dir.mkdir(parents=True, exist_ok=True)

    jobs = load_base_sample_jobs(
        base_sample_path,
        limit=limit,
        shard_index=shard_index,
        num_shards=num_shards,
    )
    if resume:
        jobs = [j for j in jobs if not (raw_ai_dir / f"{_repo_slug(j.repo_id)}.jsonl").exists()]

    completed = 0
    failed = 0
    if jobs:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures: dict[Future[BackfillResult], str] = {
                pool.submit(scan_single_repo, job, scratch_dir, raw_ai_dir, resolved_engine, timeout_sec): job.repo_id
                for job in jobs
            }
            for fut in as_completed(futures):
                res = fut.result()
                if res.status == "completed":
                    completed += 1
                else:
                    failed += 1
                    print(f"[WARN] {res.repo_id}: {res.error_msg}", file=sys.stderr)

    shutil.rmtree(scratch_dir, ignore_errors=True)
    rows = consolidate_ai_commits_parquet(raw_ai_dir, warehouse_dir / "ai_commits.parquet")
    return completed, failed, rows


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for AI-commit backfill."""
    parser = argparse.ArgumentParser(description="Zero-blame blobless AI-commit & commit-header backfill.")
    _ = parser.add_argument("--base-sample", type=Path, default=Path("samples/base_sample.json"))
    _ = parser.add_argument("--warehouse-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument("--scratch-dir", type=Path, default=Path("scratch_ai"))
    _ = parser.add_argument("--engine-bin", type=Path, default=None)
    _ = parser.add_argument("--workers", type=int, default=8)
    _ = parser.add_argument("--timeout-sec", type=int, default=180)
    _ = parser.add_argument("--limit", type=int, default=None)
    _ = parser.add_argument("--shard-index", type=int, default=0)
    _ = parser.add_argument("--num-shards", type=int, default=1)
    _ = parser.add_argument("--no-resume", action="store_true")
    return parser.parse_args(argv)


def main() -> int:
    """Run the AI-commit backfill CLI."""
    args = parse_args()
    try:
        completed, failed, rows = backfill_ai_commits(
            base_sample_path=cast(Path, args.base_sample),
            warehouse_dir=cast(Path, args.warehouse_dir),
            scratch_dir=cast(Path, args.scratch_dir),
            engine_bin=cast(Path | None, args.engine_bin),
            workers=cast(int, args.workers),
            timeout_sec=cast(int, args.timeout_sec),
            limit=cast(int | None, args.limit),
            shard_index=cast(int, args.shard_index),
            num_shards=cast(int, args.num_shards),
            resume=not bool(cast(object, args.no_resume)),
        )
    except (FileNotFoundError, ValueError, duckdb.Error) as err:
        print(f"[FAIL] AI-commit backfill failed: {err}", file=sys.stderr)
        return 1

    print(
        f"[OK]   Backfill finished: {completed} completed, {failed} failed, "
        + f"{rows} rows -> {Path(cast(Path, args.warehouse_dir)) / 'ai_commits.parquet'}"
    )
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

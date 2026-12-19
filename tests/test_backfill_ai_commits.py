"""End-to-end synthetic bare-repo tests for scripts/backfill_ai_commits.py."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import cast

import duckdb

from scripts import backfill_ai_commits, run_batch


def _git(repo: Path, *args: str, env_extra: dict[str, str] | None = None) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Alice Dev",
        "GIT_AUTHOR_EMAIL": "alice@example.com",
        "GIT_COMMITTER_NAME": "Alice Dev",
        "GIT_COMMITTER_EMAIL": "alice@example.com",
        **(env_extra or {}),
    }
    res = subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr}")


def test_backfill_ai_commits_end_to_end_and_sharding(tmp_path: Path) -> None:
    engine_bin = run_batch.default_engine_path()
    if not engine_bin.exists():
        return

    src_repo = tmp_path / "src_repo"
    src_repo.mkdir(parents=True)
    _git(src_repo, "init")
    _ = (src_repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
    _git(src_repo, "add", ".")
    _git(
        src_repo,
        "commit",
        "-m",
        "feat(api): add endpoint (#12)\n\nCloses #12\n\nCo-authored-by: Claude <noreply@anthropic.com>",
        env_extra={
            "GIT_AUTHOR_DATE": "2026-03-14T02:00:00+0000",  # Saturday 02:00 -> weekend + late_night
            "GIT_COMMITTER_DATE": "2026-03-14T02:00:00+0000",
        },
    )

    _ = (src_repo / "app.py").write_text("print('v2')\n", encoding="utf-8")
    _git(src_repo, "add", ".")
    _git(
        src_repo,
        "commit",
        "-m",
        "chore: bump deps",
        env_extra={
            "GIT_AUTHOR_NAME": "dependabot[bot]",
            "GIT_AUTHOR_EMAIL": "49699333+dependabot[bot]@users.noreply.github.com",
            "GIT_AUTHOR_DATE": "2026-03-14T02:01:00+0000",
            "GIT_COMMITTER_DATE": "2026-03-14T02:01:00+0000",
        },
    )

    sample_path = tmp_path / "base_sample.json"
    _ = sample_path.write_text(
        json.dumps(
            {
                "repos": [
                    {"repo_id": "org/demo-ai", "url": src_repo.as_uri()},
                    {"repo_id": "org/second-repo", "url": src_repo.as_uri()},
                ]
            }
        ),
        encoding="utf-8",
    )

    shard0 = backfill_ai_commits.load_base_sample_jobs(sample_path, shard_index=0, num_shards=2)
    shard1 = backfill_ai_commits.load_base_sample_jobs(sample_path, shard_index=1, num_shards=2)
    assert [j.repo_id for j in shard0] == ["org/demo-ai"]
    assert [j.repo_id for j in shard1] == ["org/second-repo"]

    warehouse_dir = tmp_path / "warehouse"
    completed, failed, rows = backfill_ai_commits.backfill_ai_commits(
        base_sample_path=sample_path,
        warehouse_dir=warehouse_dir,
        scratch_dir=tmp_path / "scratch_ai",
        engine_bin=engine_bin,
        workers=1,
        limit=1,
    )
    assert completed == 1
    assert failed == 0
    assert rows == 1

    pq_path = warehouse_dir / "ai_commits.parquet"
    assert pq_path.exists()
    with duckdb.connect() as conn:
        rec = conn.execute(
            f"""
            SELECT
                repo_id, snapshot_date, total_commits, ai_commits_in_month,
                ai_coauthored_commits, ai_bot_commits, ai_agent_json,
                conventional_commits_in_month, feat_commits_in_month,
                pr_linked_commits_in_month, issue_closing_commits_in_month,
                weekend_commits_in_month, late_night_commits_in_month
            FROM '{pq_path.as_posix()}'
            """
        ).fetchone()
    assert rec is not None
    assert rec[0] == "org/demo-ai"
    assert rec[1] == "2026-03"
    assert rec[2] == 2
    assert rec[3] == 1  # dependabot excluded!
    assert rec[4] == 1
    assert rec[5] == 0
    agents = cast(dict[str, int], json.loads(cast(str, rec[6])))
    assert agents == {"claude": 1}
    assert rec[7] == 2
    assert rec[8] == 1
    assert rec[9] == 1
    assert rec[10] == 1
    assert rec[11] == 2
    assert rec[12] == 2

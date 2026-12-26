"""Parity and contract tests for unified scrape, ingest, AI-commit, and release pipelines."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import cast

import duckdb
import pytest

from scripts import (
    build_corpus,
    build_warehouse,
    export_observatory_json,
    merge_warehouse_delta,
    verify_metadata_parity,
)


def _write_synthetic_repo_raw(raw_dir: Path, slug: str, repo_id: str) -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    ai_dir = raw_dir / "ai_commits"
    ai_dir.mkdir(parents=True, exist_ok=True)

    _ = (raw_dir / f"{slug}_history.jsonl").write_text(
        json.dumps(
            {
                "snapshot_date": "2025-01",
                "commit_hash": "a" * 40,
                "commit_timestamp": 1736899200,
                "buckets": [
                    {
                        "file_category": "source",
                        "language": "rust",
                        "author_year": 2025,
                        "line_count": 42,
                        "file_count": 2,
                    }
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    _ = (raw_dir / f"{slug}_activity.jsonl").write_text(
        json.dumps(
            {
                "snapshot_date": "2025-01",
                "commits_in_month": 3,
                "unique_authors_in_month": 2,
                "lines_added_in_month": 50,
                "lines_deleted_in_month": 10,
                "files_changed_from_prev": 2,
                "max_single_commit_files": 2,
                "is_bulk_event_suspected": False,
                "bot_commits_in_month": 1,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    _ = (raw_dir / f"{slug}_deps.jsonl").write_text(
        json.dumps(
            {
                "snapshot_date": "2025-01",
                "commit_hash": "a" * 40,
                "ecosystem": "pypi",
                "manifest_path": "pyproject.toml",
                "package": "polars",
                "version_spec": ">=1.0",
                "dep_kind": "runtime",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    _ = (raw_dir / f"{slug}_fossils.json").write_text(
        json.dumps(
            {
                "genesis": {
                    "timestamp": 1736899200,
                    "file": "src/main.rs",
                    "file_category": "source",
                    "content": "fn main() {}",
                    "year": "2025",
                    "commit": "aaaaaaa",
                    "view_commit": "a" * 40,
                    "line": 1,
                },
                "survivor": {
                    "timestamp": 1736899200,
                    "file": "src/main.rs",
                    "file_category": "source",
                    "content": "fn main() {}",
                    "year": "2025",
                    "commit": "aaaaaaa",
                    "view_commit": "a" * 40,
                    "line": 1,
                },
            }
        ),
        encoding="utf-8",
    )
    _ = (ai_dir / f"{slug}.jsonl").write_text(
        json.dumps(
            {
                "snapshot_date": "2025-01-01",
                "total_commits": 3,
                "ai_commits_in_month": 1,
                "ai_coauthored_commits": 1,
                "ai_bot_commits": 0,
                "ai_agent_json": '{"claude": 1}',
                "human_coauthored_commits": 2,
                "revert_commits_in_month": 0,
                "conventional_commits_in_month": 1,
                "feat_commits_in_month": 1,
                "fix_commits_in_month": 0,
                "refactor_commits_in_month": 0,
                "test_commits_in_month": 1,
                "pr_linked_commits_in_month": 0,
                "issue_closing_commits_in_month": 0,
                "merge_commits_in_month": 0,
                "squash_commits_in_month": 0,
                "committer_differs_from_author": 0,
                "signed_commits_in_month": 0,
                "weekend_commits_in_month": 0,
                "late_night_commits_in_month": 0,
                "burst_commits_in_month": 0,
                "active_coding_days_in_month": 1,
                "avg_commit_msg_chars": 24.0,
            }
        )
        + "\n",
        encoding="utf-8",
    )


def _repo_entry(repo_id: str, lang: str, era: str) -> dict[str, object]:
    return {
        "repo_id": repo_id,
        "url": f"https://github.com/{repo_id}.git",
        "default_branch": "main",
        "spdx_id": "MIT",
        "license_allowlisted": True,
        "license_name": "MIT License",
        "primary_language": lang,
        "era_cohort": era,
        "stratum_language": lang,
        "created_at": "2021-01-01T00:00:00Z",
        "pushed_at": "2025-01-15T00:00:00Z",
        "stargazer_count": 500,
        "fork_count": 20,
        "watchers_count": 10,
        "is_fork": False,
        "is_archived": False,
        "is_mirror": False,
        "disk_usage_kb": 100,
        "topics": ["rust"],
        "latest_release_tag": "v1.0.0",
        "latest_release_at": "2025-01-10T00:00:00Z",
        "description": "Synthetic parity test repo",
        "collected_at": "2026-01-01T00:00:00Z",
    }


def test_full_vs_delta_merge_pipeline_parity(tmp_path: Path) -> None:
    """Full scrape build and delta+merge ingest must produce identical Parquet rows and Observatory JSON."""
    repo_a = _repo_entry("org/alpha", "Rust", "2020-2022")
    repo_b = _repo_entry("org/beta", "Python", "2023+")

    # Path 1: Full scrape build
    full_dir = tmp_path / "full"
    _write_synthetic_repo_raw(full_dir / "raw", "org__alpha", "org/alpha")
    _write_synthetic_repo_raw(full_dir / "raw", "org__beta", "org/beta")
    build_corpus.write_outputs(full_dir, [repo_a, repo_b], 0, 2, "2026-01-01T00:00:00Z")
    full_counts = build_warehouse.build_warehouse(output_dir=full_dir)
    assert "ai_commits.parquet" in full_counts
    assert full_counts["ai_commits.parquet"] == 2
    _ = export_observatory_json.export_observatory_json(warehouse_dir=full_dir)

    # Path 2: Base + Delta + Merge
    base_dir = tmp_path / "base"
    _write_synthetic_repo_raw(base_dir / "raw", "org__alpha", "org/alpha")
    build_corpus.write_outputs(base_dir, [repo_a], 0, 1, "2026-01-01T00:00:00Z")
    _ = build_warehouse.build_warehouse(output_dir=base_dir)

    delta_dir = tmp_path / "delta"
    _write_synthetic_repo_raw(delta_dir / "raw", "org__beta", "org/beta")
    build_corpus.write_outputs(delta_dir, [repo_b], 0, 1, "2026-01-01T00:00:00Z")
    _ = build_warehouse.build_warehouse(output_dir=delta_dir)

    merged_dir = tmp_path / "merged"
    _ = merge_warehouse_delta.merge_warehouse_delta(base_dir, delta_dir, merged_dir)
    _ = export_observatory_json.export_observatory_json(warehouse_dir=merged_dir)

    # Compare every Parquet table row-by-row (ordered by all columns)
    tables = [
        "repos_metadata.parquet",
        "snapshots.parquet",
        "snapshot_activity.parquet",
        "dependencies.parquet",
        "fossils_metadata.parquet",
        "ai_commits.parquet",
    ]
    with duckdb.connect() as conn:
        for table in tables:
            full_rows = conn.execute(f"SELECT * FROM '{(full_dir / table).as_posix()}' ORDER BY ALL").fetchall()
            merged_rows = conn.execute(f"SELECT * FROM '{(merged_dir / table).as_posix()}' ORDER BY ALL").fetchall()
            assert full_rows == merged_rows, f"Row mismatch in {table}"

    # Compare Observatory index.json repo entries (excluding generated_at timestamp)
    full_idx_path = full_dir / "observatory_export" / "index.json"
    merged_idx_path = merged_dir / "observatory_export" / "index.json"
    full_idx = cast(dict[str, object], json.loads(full_idx_path.read_text(encoding="utf-8")))
    merged_idx = cast(dict[str, object], json.loads(merged_idx_path.read_text(encoding="utf-8")))
    assert full_idx["repos"] == merged_idx["repos"]

    # Verify telemetry.json auto-evaluated all 6 hypotheses (H1-H6) with methodology.js keys
    tel_path = merged_dir / "observatory_export" / "telemetry.json"
    tel_payload = cast(dict[str, object], json.loads(tel_path.read_text(encoding="utf-8")))
    hyps = cast(list[dict[str, object]], tel_payload["hypotheses"])
    assert [h["id"] for h in hyps] == ["H1", "H2", "H3", "H4", "H5", "H6"]
    expected_keys = {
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
    }
    for h in hyps:
        assert expected_keys.issubset(h.keys())

    # Standardized parity check passes on merged_dir
    total_meta, completed = verify_metadata_parity.verify_metadata_parity(merged_dir)
    assert total_meta == 2
    assert completed == 0

    # Parity check must reject empty hypotheses in telemetry.json
    bad_tel = dict(tel_payload)
    bad_tel["hypotheses"] = []
    _ = tel_path.write_text(json.dumps(bad_tel), encoding="utf-8")
    with pytest.raises(ValueError, match="must have 6 items"):
        _ = verify_metadata_parity.verify_metadata_parity(merged_dir)


def test_verify_metadata_parity_catches_blank_and_missing_runs(tmp_path: Path) -> None:
    """verify_metadata_parity must reject blank primary_language/era_cohort and missing completed runs."""
    wh = tmp_path / "wh"
    _write_synthetic_repo_raw(wh / "raw", "org__alpha", "org/alpha")
    build_corpus.write_outputs(wh, [_repo_entry("org/alpha", "Rust", "2020-2022")], 0, 1, "2026-01-01T00:00:00Z")
    _ = build_warehouse.build_warehouse(output_dir=wh)

    runs_db = wh / "runs.db"
    with sqlite3.connect(runs_db) as conn:
        _ = conn.execute("CREATE TABLE repo_runs (repo_id TEXT PRIMARY KEY, status TEXT)")
        _ = conn.execute("INSERT INTO repo_runs VALUES ('org/alpha', 'completed')")

    total_meta, completed = verify_metadata_parity.verify_metadata_parity(wh, runs_db=runs_db, check_observatory=False)
    assert (total_meta, completed) == (1, 1)

    with sqlite3.connect(runs_db) as conn:
        _ = conn.execute("INSERT INTO repo_runs VALUES ('org/missing', 'completed')")
    with pytest.raises(ValueError, match="org/missing"):
        _ = verify_metadata_parity.verify_metadata_parity(wh, runs_db=runs_db, check_observatory=False)


def test_workflow_automation_and_20_shard_contracts() -> None:
    """Verify 20-shard ingest, quarterly Feb/May/Aug/Nov Zenodo schedule, and parity gates."""
    wf_dir = Path(".github/workflows")

    ingest_text = (wf_dir / "ingest_repo_requests.yml").read_text(encoding="utf-8")
    assert "shard: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]" in ingest_text
    assert "--num-shards 20" in ingest_text
    assert "verify_metadata_parity.py" in ingest_text
    assert "evaluate_hypotheses.py" in ingest_text
    assert ingest_text.index("evaluate_hypotheses.py") < ingest_text.index("export_observatory_json.py")
    assert "resume_run_id" in ingest_text

    zenodo_text = (wf_dir / "publish_zenodo.yml").read_text(encoding="utf-8")
    assert 'cron: "0 6 5 2,5,8,11 *"' in zenodo_text
    assert "environment: zenodo-production" in zenodo_text
    assert "verify_metadata_parity.py" in zenodo_text
    assert "ai_commits.parquet" in zenodo_text

    hf_text = (wf_dir / "publish_huggingface.yml").read_text(encoding="utf-8")
    assert "verify_metadata_parity.py" in hf_text
    assert "ai_commits.parquet" in hf_text

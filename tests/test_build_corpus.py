"""Unit and integration tests for scripts/build_corpus.py."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import cast

import duckdb
import pytest

from scripts import build_corpus
from scripts.build_corpus import JsonDict


def _make_repo_node(
    name: str,
    *,
    lang: str = "Python",
    is_fork: bool = False,
    is_archived: bool = False,
    is_mirror: bool = False,
    disk_usage: int = 12_000,
    days_ago: int = 5,
    topics: list[str] | None = None,
    spdx_id: str = "MIT",
) -> JsonDict:
    now = datetime.now(timezone.utc)
    return {
        "nameWithOwner": name,
        "url": f"https://github.com/{name}",
        "description": f"Repo {name}",
        "defaultBranchRef": {"name": "main"},
        "licenseInfo": {"spdxId": spdx_id, "name": f"{spdx_id} License"},
        "primaryLanguage": {"name": lang} if lang else None,
        "createdAt": "2020-01-15T00:00:00Z",
        "pushedAt": (now - timedelta(days=days_ago)).isoformat().replace("+00:00", "Z"),
        "stargazerCount": 2500,
        "forkCount": 120,
        "watchers": {"totalCount": 45},
        "isFork": is_fork,
        "isArchived": is_archived,
        "isMirror": is_mirror,
        "isDisabled": False,
        "diskUsage": disk_usage,
        "repositoryTopics": {"nodes": [{"topic": {"name": t}} for t in (topics or ["cli"])]},
        "latestRelease": {"tagName": "v1.0.0", "publishedAt": "2025-01-01T00:00:00Z"},
    }


@pytest.mark.parametrize("total_repos", [30, 300, 600, 1000])
def test_scale_strata_sums_exactly_and_preserves_order(total_repos: int) -> None:
    strata = build_corpus.scale_strata(total_repos)
    assert len(strata) == 15
    assert sum(s.target_count for s in strata) == total_repos
    if total_repos == 300:
        assert strata[0].target_count == 25
        assert strata[-1].target_count == 5


def test_is_eligible_repo_filters_bad_candidates() -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=90)
    assert build_corpus.is_eligible_repo(_make_repo_node("org/good"), cutoff) is True
    assert build_corpus.is_eligible_repo(_make_repo_node("org/fork", is_fork=True), cutoff) is False
    assert build_corpus.is_eligible_repo(_make_repo_node("org/arch", is_archived=True), cutoff) is False
    assert build_corpus.is_eligible_repo(_make_repo_node("org/mir", is_mirror=True), cutoff) is False
    assert build_corpus.is_eligible_repo(_make_repo_node("org/huge", disk_usage=600_000), cutoff) is False
    assert build_corpus.is_eligible_repo(_make_repo_node("org/stale", days_ago=120), cutoff) is False
    assert build_corpus.is_eligible_repo(_make_repo_node("org/nolang", lang=""), cutoff) is False
    assert build_corpus.is_eligible_repo(_make_repo_node("org/aw", topics=["awesome-list"]), cutoff) is False


def test_build_corpus_300_stratified_and_parquet_schema(tmp_path: Path) -> None:
    call_counter = {"n": 0}

    def fake_graphql(_token: str, search_query: str, _cursor: str | None) -> JsonDict:
        call_counter["n"] += 1
        prefix = f"q{call_counter['n']}"
        nodes = [
            _make_repo_node(f"{prefix}/fork-skip", is_fork=True),
            _make_repo_node(f"{prefix}/huge-skip", disk_usage=700_000),
            _make_repo_node(f"{prefix}/awesome-skip", topics=["awesome-list"]),
            _make_repo_node("shared/duplicate-repo"),
        ]
        lang = "Rust" if "Rust" in search_query else "Python"
        for idx in range(30):
            nodes.append(_make_repo_node(f"{prefix}/valid-{idx}", lang=lang))
        return {
            "rateLimit": {"cost": 1, "remaining": 4999 - call_counter["n"]},
            "search": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": nodes,
            },
        }

    out_dir = tmp_path / "warehouse"
    records, points = build_corpus.build_corpus(
        github_token="fake-token",
        total_repos=300,
        output_dir=out_dir,
        dry_run=False,
        query_fn=fake_graphql,
    )

    assert len(records) == 300
    assert len({r["repo_id"] for r in records}) == 300
    assert points < 100
    assert all(
        not r["is_fork"]
        and not r["is_archived"]
        and isinstance(r["disk_usage_kb"], int)
        and r["disk_usage_kb"] <= 500_000
        for r in records
    )

    manifest = cast(JsonDict, json.loads((out_dir / "corpus_manifest.json").read_text(encoding="utf-8")))
    assert manifest["total_selected"] == 300
    strata_counts = cast(dict[str, int], manifest["strata_counts"])
    assert sum(strata_counts.values()) == 300

    with sqlite3.connect(out_dir / "metadata_cache.db") as conn:
        cache_row = cast(
            tuple[int] | None,
            conn.execute("SELECT COUNT(*) FROM repo_metadata_cache").fetchone(),
        )
    assert cache_row is not None and cache_row[0] == 300

    parquet_path = out_dir / "repos_metadata.parquet"
    with duckdb.connect() as conn:
        count_row = conn.execute(f"SELECT COUNT(*) FROM '{parquet_path.as_posix()}'").fetchone()
        assert count_row is not None
        row_count = cast(int, count_row[0])
        columns = {
            cast(str, row[0]) for row in conn.execute(f"DESCRIBE SELECT * FROM '{parquet_path.as_posix()}'").fetchall()
        }
    assert row_count == 300
    assert {
        "repo_id",
        "url",
        "default_branch",
        "spdx_id",
        "license_name",
        "primary_language",
        "era_cohort",
        "stratum_language",
        "created_at",
        "pushed_at",
        "stargazer_count",
        "fork_count",
        "watchers_count",
        "is_fork",
        "is_archived",
        "is_mirror",
        "disk_usage_kb",
        "topics",
        "latest_release_tag",
        "latest_release_at",
        "description",
        "collected_at",
    }.issubset(columns)


def test_build_corpus_dry_run_writes_no_files(tmp_path: Path) -> None:
    def fake_graphql(_token: str, _query: str, _cursor: str | None) -> JsonDict:
        return {
            "rateLimit": {"cost": 1, "remaining": 4999},
            "search": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [_make_repo_node(f"org/r-{i}") for i in range(5)],
            },
        }

    out_dir = tmp_path / "dry_warehouse"
    records, points = build_corpus.build_corpus(
        github_token="fake-token",
        total_repos=30,
        output_dir=out_dir,
        dry_run=True,
        query_fn=fake_graphql,
    )
    assert len(records) > 0
    assert points <= 20
    assert not out_dir.exists()


def test_seed_manifest_preserves_existing_and_fills_delta(tmp_path: Path) -> None:
    counter = 0

    def fake_graphql(_token: str, _query: str, _cursor: str | None) -> JsonDict:
        nonlocal counter
        nodes: list[JsonDict] = []
        for _ in range(30):
            counter += 1
            nodes.append(_make_repo_node(f"org/seed-or-new-{counter}"))
        return {
            "rateLimit": {"cost": 1, "remaining": 4999},
            "search": {"pageInfo": {"hasNextPage": False}, "nodes": nodes},
        }

    out_dir = tmp_path / "warehouse"
    initial_records, _ = build_corpus.build_corpus(
        github_token="fake-token",
        total_repos=30,
        output_dir=out_dir,
        query_fn=fake_graphql,
    )
    assert len(initial_records) == 30
    initial_ids = [cast(str, r["repo_id"]) for r in initial_records]

    seed_manifest = out_dir / "corpus_manifest.json"
    expanded_records, _ = build_corpus.build_corpus(
        github_token="fake-token",
        total_repos=300,
        output_dir=out_dir,
        query_fn=fake_graphql,
        seed_manifest_path=seed_manifest,
    )
    assert len(expanded_records) == 300
    expanded_ids = [cast(str, r["repo_id"]) for r in expanded_records]
    assert len(set(expanded_ids)) == 300
    assert expanded_ids[:30] == initial_ids

    parquet_path = out_dir / "repos_metadata.parquet"
    with duckdb.connect() as conn:
        count_row = conn.execute(f"SELECT COUNT(DISTINCT repo_id) FROM '{parquet_path.as_posix()}'").fetchone()
    assert count_row is not None and count_row[0] == 300

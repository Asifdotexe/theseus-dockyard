"""Unit and integration tests for scripts/ingest_repo_requests.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import ingest_repo_requests
from scripts.ingest_repo_requests import JsonDict, RepoRequestIssue


def _make_node(
    name: str,
    *,
    is_private: bool = False,
    is_empty: bool = False,
    is_fork: bool = False,
    is_archived: bool = False,
    is_mirror: bool = False,
    is_disabled: bool = False,
    lang: str | None = "Rust",
    disk_usage: int = 5_000,
    topics: list[str] | None = None,
    has_default_branch: bool = True,
) -> JsonDict:
    return {
        "nameWithOwner": name,
        "url": f"https://github.com/{name}",
        "description": f"Desc {name}",
        "defaultBranchRef": {"name": "main"} if has_default_branch else None,
        "licenseInfo": {"spdxId": "MIT", "name": "MIT License"},
        "primaryLanguage": {"name": lang} if lang else None,
        "createdAt": "2021-05-01T00:00:00Z",
        "pushedAt": "2025-01-01T00:00:00Z",
        "stargazerCount": 4200,
        "forkCount": 100,
        "watchers": {"totalCount": 50},
        "isPrivate": is_private,
        "isEmpty": is_empty,
        "isFork": is_fork,
        "isArchived": is_archived,
        "isMirror": is_mirror,
        "isDisabled": is_disabled,
        "diskUsage": disk_usage,
        "repositoryTopics": {"nodes": [{"topic": {"name": t}} for t in (topics or ["systems"])]},
        "latestRelease": {"tagName": "v1.0.0", "publishedAt": "2025-02-01T00:00:00Z"},
    }


def test_parse_repo_from_issue_body_handles_variants() -> None:
    assert ingest_repo_requests.parse_repo_from_issue_body("### URL\nhttps://github.com/Org/Repo.git/") == (
        "Org",
        "Repo",
    )
    assert ingest_repo_requests.parse_repo_from_issue_body("https://github.com/org/repo?tab=readme") == ("org", "repo")
    assert ingest_repo_requests.parse_repo_from_issue_body("not a github url") is None


def test_validate_repo_requests_single_batched_graphql_and_filters() -> None:
    issues = [
        RepoRequestIssue(1, "Req 1", "https://github.com/org/valid-one", "alice", "u1"),
        RepoRequestIssue(2, "Req 2", "https://github.com/org/private-repo", "bob", "u2"),
        RepoRequestIssue(3, "Req 3", "https://github.com/org/missing-repo", "carol", "u3"),
        RepoRequestIssue(4, "Req 4", "https://github.com/org/empty-repo", "dave", "u4"),
        RepoRequestIssue(5, "Req 5", "https://github.com/org/fork-repo", "eve", "u5"),
        RepoRequestIssue(6, "Req 6", "https://github.com/org/curated-repo", "frank", "u6"),
        RepoRequestIssue(7, "Req 7", "https://github.com/org/old-alias", "grace", "u7"),
        RepoRequestIssue(8, "Req 8", "https://github.com/ORG/VALID-ONE", "heidi", "u8"),
        RepoRequestIssue(9, "Req 9", "no url here", "ivan", "u9"),
    ]

    graphql_calls = {"count": 0}

    def fake_graphql(_token: str, query: str) -> JsonDict:
        graphql_calls["count"] += 1
        assert "r0: repository" in query
        assert "r7: repository" in query
        return {
            "rateLimit": {"cost": 1, "remaining": 4999},
            "r0": _make_node("org/valid-one"),
            "r1": _make_node("org/private-repo", is_private=True),
            "r2": None,
            "r3": _make_node("org/empty-repo", is_empty=True),
            "r4": _make_node("org/fork-repo", is_fork=True),
            "r5": _make_node("org/curated-repo", topics=["curated-list"]),
            "r6": _make_node("org/already-in-base"),
            "r7": _make_node("org/valid-one"),
        }

    accepted, rejected, points = ingest_repo_requests.validate_repo_requests(
        issues=issues,
        existing_repo_ids={"org/already-in-base"},
        github_token="tok",
        graphql_fn=fake_graphql,
    )

    assert graphql_calls["count"] == 1
    assert points == 1
    assert [c.issue_number for c in accepted] == [1]
    assert accepted[0].record["repo_id"] == "org/valid-one"

    reasons = {r.issue_number: r.reason for r in rejected}
    assert reasons[2] == "private repository"
    assert reasons[3] == "repository not found or inaccessible"
    assert reasons[4] == "empty repository (no default branch)"
    assert reasons[5] == "fork repository"
    assert "curated-list" in reasons[6]
    assert reasons[7] == "duplicate (already in corpus)"
    assert reasons[8] == "duplicate within current batch"
    assert reasons[9] == "invalid or missing GitHub repository URL"


def test_update_total_sample_preserves_base_and_is_idempotent(tmp_path: Path) -> None:
    base_path = tmp_path / "base_sample.json"
    base_content = json.dumps({"repos": [{"repo_id": "org/base-1"}]}, indent=2)
    _ = base_path.write_text(base_content, encoding="utf-8")

    total_path = tmp_path / "total_sample.json"
    delta_path = tmp_path / "delta_corpus_manifest.json"
    issue = RepoRequestIssue(10, "Req 10", "https://github.com/org/new-repo", "alice", "u10")
    candidate = ingest_repo_requests.AcceptedCandidate(
        issue_number=10,
        author_login="alice",
        record={
            "repo_id": "org/new-repo",
            "url": "https://github.com/org/new-repo",
            "stratum_language": "rust",
            "era_cohort": "2019_2022",
            "primary_language": "Rust",
            "stargazer_count": 100,
        },
    )

    first = ingest_repo_requests.update_total_sample(total_path, [candidate])
    second = ingest_repo_requests.update_total_sample(total_path, [candidate])
    _ = ingest_repo_requests.write_delta_manifest(delta_path, [candidate])

    assert first["total_repos"] == 1
    assert second["total_repos"] == 1
    assert first["total_sample_sha256"] == second["total_sample_sha256"]
    assert base_path.read_text(encoding="utf-8") == base_content

    ingest_repo_requests.verify_staging_invariants(
        fetched_issues=[issue],
        accepted=[candidate],
        rejected=[],
        base_sample_path=base_path,
        total_sample_path=total_path,
        delta_manifest_path=delta_path,
    )


def test_verify_staging_invariants_rejects_unaccounted_issue(tmp_path: Path) -> None:
    base_path = tmp_path / "base_sample.json"
    _ = base_path.write_text(json.dumps({"repos": []}), encoding="utf-8")
    total_path = tmp_path / "total_sample.json"
    delta_path = tmp_path / "delta.json"

    with pytest.raises(AssertionError, match="Unaccounted"):
        ingest_repo_requests.verify_staging_invariants(
            fetched_issues=[RepoRequestIssue(99, "Req", "https://github.com/a/b", "u", "h")],
            accepted=[],
            rejected=[],
            base_sample_path=base_path,
            total_sample_path=total_path,
            delta_manifest_path=delta_path,
        )


def test_upsert_staged_issue_and_close_processed_issues() -> None:
    calls: list[tuple[str, str, JsonDict | None]] = []

    def fake_rest(method: str, url: str, _token: str, payload: JsonDict | None = None) -> object:
        calls.append((method, url, payload))
        if method == "GET":
            return [
                {
                    "number": 77,
                    "title": "Staged Repo Requests (2026-12)",
                    "body": "old",
                    "user": {"login": "bot"},
                    "html_url": "https://github.com/o/r/issues/77",
                }
            ]
        return {"number": 77, "html_url": "https://github.com/o/r/issues/77"}

    num, url = ingest_repo_requests.upsert_staged_issue("o/r", "tok", "2026-12", "new body", rest_fn=fake_rest)
    assert num == 77
    assert url.endswith("/77")
    assert any(m == "PATCH" and u.endswith("/issues/77") for m, u, _ in calls)

    calls.clear()
    acc = [
        ingest_repo_requests.AcceptedCandidate(
            issue_number=12,
            author_login="alice",
            record={"repo_id": "org/new-repo"},
        )
    ]
    rej = [
        ingest_repo_requests.RejectedCandidate(
            issue_number=13,
            author_login="bob",
            raw_input="org/priv",
            reason="private repository",
        )
    ]
    ingest_repo_requests.close_processed_issues("o/r", "tok", 77, acc, rej, rest_fn=fake_rest)
    assert len(calls) == 4
    assert any(
        m == "PATCH" and u.endswith("/issues/12") and p == {"state": "closed", "state_reason": "completed"}
        for m, u, p in calls
    )
    assert any(
        m == "PATCH" and u.endswith("/issues/13") and p == {"state": "closed", "state_reason": "not_planned"}
        for m, u, p in calls
    )


def test_bulk_issue_parsing_chunking_mixed_invariants_and_closure(tmp_path: Path) -> None:
    bulk_body = """### GitHub Repository URL(s)

# comment line ignored
https://github.com/org/bulk-a, org/bulk-b
org/bulk-a
https://github.com/org/bulk-priv
bad-token

### Why should this repo be included?
Because bulk.
"""
    issue = RepoRequestIssue(200, "Bulk", bulk_body, "alice", "u200")
    calls = {"count": 0}

    def fake_graphql(_token: str, _query: str) -> JsonDict:
        calls["count"] += 1
        return {
            "rateLimit": {"cost": 1, "remaining": 4999},
            "r0": _make_node("org/bulk-a"),
            "r1": _make_node("org/bulk-b"),
            "r2": _make_node("org/bulk-a"),
            "r3": _make_node("org/bulk-priv", is_private=True),
        }

    accepted, rejected, _ = ingest_repo_requests.validate_repo_requests(
        issues=[issue],
        existing_repo_ids=set(),
        github_token="tok",
        graphql_fn=fake_graphql,
    )
    assert calls["count"] == 1
    assert [c.record["repo_id"] for c in accepted] == ["org/bulk-a", "org/bulk-b"]
    assert len(rejected) == 3

    base_path = tmp_path / "base_sample.json"
    _ = base_path.write_text(json.dumps({"repos": []}), encoding="utf-8")
    total_path = tmp_path / "total_sample.json"
    delta_path = tmp_path / "delta.json"
    _ = ingest_repo_requests.update_total_sample(total_path, accepted)
    _ = ingest_repo_requests.write_delta_manifest(delta_path, accepted)

    ingest_repo_requests.verify_staging_invariants(
        fetched_issues=[issue],
        accepted=accepted,
        rejected=rejected,
        base_sample_path=base_path,
        total_sample_path=total_path,
        delta_manifest_path=delta_path,
    )

    rest_calls: list[tuple[str, str, JsonDict | None]] = []

    def fake_rest(method: str, url: str, _token: str, payload: JsonDict | None = None) -> object:
        rest_calls.append((method, url, payload))
        return {}

    ingest_repo_requests.close_processed_issues("o/r", "tok", 88, accepted, rejected, rest_fn=fake_rest)
    assert len(rest_calls) == 2
    assert "2 accepted, 3 rejected" in str(rest_calls[0][2])
    assert rest_calls[1][2] == {"state": "closed", "state_reason": "completed"}


def test_bulk_graphql_chunks_120_candidates_into_3_calls() -> None:
    lines = "\n".join(f"org/repo-{i}" for i in range(120))
    issue = RepoRequestIssue(300, "120 repos", lines, "bob", "u300")
    calls = {"count": 0}

    def fake_graphql(_token: str, _query: str) -> JsonDict:
        idx_offset = calls["count"] * 50
        calls["count"] += 1
        data: JsonDict = {"rateLimit": {"cost": 1, "remaining": 4999}}
        for i in range(50):
            data[f"r{i}"] = _make_node(f"org/repo-{idx_offset + i}")
        return data

    accepted, rejected, _ = ingest_repo_requests.validate_repo_requests(
        issues=[issue],
        existing_repo_ids=set(),
        github_token="tok",
        graphql_fn=fake_graphql,
    )
    assert calls["count"] == 3
    assert len(accepted) == 120
    assert rejected == []

    body = ingest_repo_requests.render_staged_issue_body("2026-12", accepted * 10, [], "abc", 3)
    assert len(body) <= ingest_repo_requests.MAX_GITHUB_BODY_CHARS

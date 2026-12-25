"""Validate, deduplicate, and stage monthly `repo-request` GitHub issues."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, cast

import duckdb
from dotenv import load_dotenv

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import build_corpus, freeze_base_sample
from scripts.build_corpus import _as_dict, _as_int, _as_list, _as_str

GITHUB_API_BASE = "https://api.github.com"
GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
BATCH_SIZE = 50
MAX_GITHUB_BODY_CHARS = 60_000
STAGED_LABEL = "staged-repo-requests"
REQUEST_LABEL = "repo-request"

REQUEST_EXCLUDED_TOPICS = build_corpus.EXCLUDED_TOPICS | frozenset(
    {"curated-list", "cheatsheet", "free-programming-books", "dotfiles"}
)

REPO_URL_PATTERN = re.compile(
    r"^https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?(?:[?#].*)?$",
    re.IGNORECASE,
)
REPO_SHORTHAND_PATTERN = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?$")

JsonDict = dict[str, object]
GraphQLBatchFn = Callable[[str, str], JsonDict]
RestRequestFn = Callable[[str, str, str, JsonDict | None], object]


@dataclass(frozen=True)
class ParsedCandidate:
    """Single parsed repository token extracted from a ``repo-request`` issue."""

    issue_number: int
    author_login: str
    raw_input: str
    target: tuple[str, str] | None


@dataclass(frozen=True)
class RepoRequestIssue:
    """Open GitHub issue carrying a `repo-request` submission."""

    number: int
    title: str
    body: str
    author_login: str
    html_url: str


@dataclass(frozen=True)
class RejectedCandidate:
    """Rejected repository candidate with machine- and human-readable reason."""

    issue_number: int
    author_login: str
    raw_input: str
    reason: str


@dataclass(frozen=True)
class AcceptedCandidate:
    """Validated and deduplicated repository candidate ready for staging."""

    issue_number: int
    author_login: str
    record: JsonDict


def _parse_repo_token(token: str) -> tuple[str, str] | None:
    cleaned = token.strip().strip("<>").strip("`")
    if not cleaned:
        return None
    match = REPO_URL_PATTERN.match(cleaned) or REPO_SHORTHAND_PATTERN.match(cleaned)
    if not match:
        return None
    owner, name = match.group(1).strip(), match.group(2).strip()
    if not owner or not name or owner in {".", ".."} or name in {".", ".."}:
        return None
    return owner, name


def _extract_repo_section(body: str) -> str:
    """Extract the ``GitHub Repository URL(s)`` form section when present, else return full body."""
    lines = (body or "").splitlines()
    captured: list[str] = []
    in_section = False
    found_heading = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("### "):
            heading = stripped[4:].strip().lower()
            if heading.startswith("github repository url"):
                in_section = True
                found_heading = True
                continue
            if in_section:
                break
        elif in_section:
            captured.append(line)
    return "\n".join(captured) if found_heading else (body or "")


def parse_repo_from_issue_body(body: str) -> tuple[str, str] | None:
    """Extract the first ``(owner, name)`` from a GitHub repository URL or shorthand in an issue body.

    :param body: Raw Markdown body of a ``repo-request`` GitHub issue.
    """
    candidates = extract_candidates_from_body(body)
    for raw_input in candidates:
        parsed = _parse_repo_token(raw_input)
        if parsed is not None:
            return parsed
    return None


def extract_candidates_from_body(body: str) -> list[str]:
    """Extract all non-comment repository tokens from an issue body.

    :param body: Raw Markdown body of a ``repo-request`` GitHub issue.
    """
    section = _extract_repo_section(body)
    tokens: list[str] = []
    for raw_line in section.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        for part in line.split(","):
            token = part.strip()
            if token and not token.startswith("#"):
                tokens.append(token)
    return tokens


def extract_candidates_from_issue(issue: RepoRequestIssue) -> list[ParsedCandidate]:
    """Extract all ``ParsedCandidate`` entries from a ``repo-request`` issue.

    :param issue: Open ``repo-request`` GitHub issue.
    """
    raw_tokens = extract_candidates_from_body(issue.body)
    if not raw_tokens:
        return [
            ParsedCandidate(
                issue_number=issue.number,
                author_login=issue.author_login,
                raw_input=issue.title,
                target=None,
            )
        ]
    return [
        ParsedCandidate(
            issue_number=issue.number,
            author_login=issue.author_login,
            raw_input=token,
            target=_parse_repo_token(token),
        )
        for token in raw_tokens
    ]


def _default_rest_request(method: str, url: str, token: str, payload: JsonDict | None = None) -> object:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "theseus-dockyard-ingest",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"

    for attempt in range(3):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with cast(BinaryIO, urllib.request.urlopen(req, timeout=30)) as resp:
                raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as err:
            if err.code in {502, 503, 504} and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    raise RuntimeError("Unreachable REST retry exit")


def _default_graphql_request(github_token: str, query: str) -> JsonDict:
    payload = json.dumps({"query": query}).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {github_token}",
        "Content-Type": "application/json",
        "Accept": "application/vnd.github+json",
        "User-Agent": "theseus-dockyard-ingest",
    }
    for attempt in range(3):
        req = urllib.request.Request(GITHUB_GRAPHQL_URL, data=payload, headers=headers, method="POST")
        try:
            with cast(BinaryIO, urllib.request.urlopen(req, timeout=30)) as resp:
                raw = resp.read().decode("utf-8")
            parsed = cast(JsonDict, json.loads(raw))
            errors = _as_list(parsed.get("errors"))
            non_not_found = [e for e in errors if _as_str(_as_dict(e).get("type")).upper() != "NOT_FOUND"]
            if non_not_found or "data" not in parsed:
                raise RuntimeError(f"GitHub GraphQL error: {errors}")
            return _as_dict(parsed.get("data"))
        except urllib.error.HTTPError as err:
            if err.code in {502, 503, 504} and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    raise RuntimeError("Unreachable GraphQL retry exit")


def _graphql_string(value: str) -> str:
    return json.dumps(value)


def build_batched_repo_query(targets: list[tuple[str, str]]) -> str:
    """Build a single aliased GraphQL query validating up to ``BATCH_SIZE`` repositories.

    :param targets: List of ``(owner, name)`` repository tuples to query.
    """
    fields = """
      nameWithOwner
      url
      description
      defaultBranchRef { name }
      licenseInfo { spdxId name }
      primaryLanguage { name }
      createdAt
      pushedAt
      stargazerCount
      forkCount
      watchers { totalCount }
      isPrivate
      isEmpty
      isFork
      isArchived
      isMirror
      isDisabled
      diskUsage
      repositoryTopics(first: 20) {
        nodes { topic { name } }
      }
      latestRelease {
        tagName
        publishedAt
      }
    """
    aliases = [
        f"r{idx}: repository(owner: {_graphql_string(owner)}, name: {_graphql_string(name)}) {{{fields}}}"
        for idx, (owner, name) in enumerate(targets)
    ]
    return "query {\n  rateLimit { cost remaining }\n  " + "\n  ".join(aliases) + "\n}"


def fetch_open_repo_requests(
    repo_slug: str,
    github_token: str,
    rest_fn: RestRequestFn = _default_rest_request,
    label: str = REQUEST_LABEL,
) -> list[RepoRequestIssue]:
    """Fetch all open GitHub issues carrying ``label``.

    :param repo_slug: Target GitHub repository in ``owner/repo`` format.
    :param github_token: GitHub token for REST API authentication.
    :param rest_fn: Callable executing REST requests (injectable for testing).
    :param label: Issue label to filter on (defaults to ``repo-request``).
    """
    issues: list[RepoRequestIssue] = []
    page = 1
    encoded_label = urllib.parse.quote(label)
    while True:
        url = f"{GITHUB_API_BASE}/repos/{repo_slug}/issues?state=open&labels={encoded_label}&per_page=100&page={page}"
        raw_page = _as_list(rest_fn("GET", url, github_token, None))
        if not raw_page:
            break
        for item in raw_page:
            d = _as_dict(item)
            if "pull_request" in d:
                continue
            number = _as_int(d.get("number"))
            if number <= 0:
                continue
            issues.append(
                RepoRequestIssue(
                    number=number,
                    title=_as_str(d.get("title")),
                    body=_as_str(d.get("body")),
                    author_login=_as_str(_as_dict(d.get("user")).get("login"), "unknown"),
                    html_url=_as_str(d.get("html_url")),
                )
            )
        if len(raw_page) < 100:
            break
        page += 1
    return issues


def load_existing_repo_ids(
    base_sample_path: Path,
    total_sample_path: Path,
    corpus_manifest_path: Path | None = None,
    warehouse_parquet_path: Path | None = None,
) -> set[str]:
    """Load canonical lowercase ``repo_id`` values across all active corpus sources.

    :param base_sample_path: Path to frozen ``samples/base_sample.json``.
    :param total_sample_path: Path to ``samples/total_sample.json`` additions manifest.
    :param corpus_manifest_path: Optional path to ``warehouse/corpus_manifest.json``.
    :param warehouse_parquet_path: Optional path to ``repos_metadata.parquet``.
    """
    existing: set[str] = set()
    for path in (base_sample_path, total_sample_path, corpus_manifest_path):
        if path is None or not path.exists():
            continue
        payload = _as_dict(cast(object, json.loads(path.read_text(encoding="utf-8"))))
        for raw_item in _as_list(payload.get("repos")):
            rid = _as_str(_as_dict(raw_item).get("repo_id")).strip().lower()
            if rid:
                existing.add(rid)

    if warehouse_parquet_path is not None and warehouse_parquet_path.exists():
        with duckdb.connect() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT LOWER(repo_id) FROM '{warehouse_parquet_path.as_posix()}' WHERE repo_id IS NOT NULL"
            ).fetchall()
        for row in rows:
            if row and isinstance(row[0], str) and row[0]:
                existing.add(row[0].strip().lower())
    return existing


def classify_rejection_reason(node: JsonDict | None) -> str | None:
    """Return a short rejection reason if ``node`` fails eligibility, or ``None`` if valid.

    :param node: Raw GraphQL repository node dictionary, or ``None`` when missing.
    """
    if not node or not _as_str(node.get("nameWithOwner")):
        return "repository not found or inaccessible"
    if node.get("isPrivate"):
        return "private repository"
    if node.get("isEmpty") or node.get("defaultBranchRef") is None:
        return "empty repository (no default branch)"
    if node.get("isFork"):
        return "fork repository"
    if node.get("isArchived"):
        return "archived repository"
    if node.get("isMirror"):
        return "mirror repository"
    if node.get("isDisabled"):
        return "disabled repository"
    if node.get("primaryLanguage") is None:
        return "no primary programming language detected"
    disk_usage = node.get("diskUsage")
    if not isinstance(disk_usage, int) or isinstance(disk_usage, bool) or disk_usage <= 0:
        return "empty repository (diskUsage <= 0)"
    if disk_usage > build_corpus.MAX_DISK_USAGE_KB:
        return f"repository exceeds {build_corpus.MAX_DISK_USAGE_KB} KB limit ({disk_usage} KB)"
    matched_topics = sorted(set(build_corpus._extract_topics(node)) & REQUEST_EXCLUDED_TOPICS)
    if matched_topics:
        return f"excluded topic(s): {', '.join(matched_topics)}"
    return None


def assign_stratum(node: JsonDict) -> build_corpus.StratumQuota:
    """Assign ``(stratum_language, era_cohort)`` matching ``STRATA_SPEC`` conventions.

    :param node: Validated GraphQL repository node dictionary.
    """
    lang = _as_str(_as_dict(node.get("primaryLanguage")).get("name")).strip().lower()
    if lang == "python":
        stratum_language = "python"
    elif lang in {"typescript", "javascript"}:
        stratum_language = "typescript_js"
    elif lang == "rust":
        stratum_language = "rust"
    elif lang == "go":
        stratum_language = "go"
    elif lang in {"c", "c++", "java"}:
        stratum_language = "systems"
    else:
        stratum_language = "other"

    created_raw = _as_str(node.get("createdAt"))
    year = int(created_raw[:4]) if len(created_raw) >= 4 and created_raw[:4].isdigit() else 2023
    if year <= 2018:
        era_cohort = "pre_2018"
    elif year <= 2022:
        era_cohort = "2019_2022"
    else:
        era_cohort = "2023_2026"

    return build_corpus.StratumQuota(
        stratum_language=stratum_language,
        era_cohort=era_cohort,
        search_qualifiers="",
        target_count=0,
    )


def validate_repo_requests(
    issues: list[RepoRequestIssue],
    existing_repo_ids: set[str],
    github_token: str,
    graphql_fn: GraphQLBatchFn = _default_graphql_request,
) -> tuple[list[AcceptedCandidate], list[RejectedCandidate], int]:
    """Validate all ``repo-request`` issues via batched GraphQL queries.

    :param issues: Open ``repo-request`` issues fetched from GitHub.
    :param existing_repo_ids: Lowercase canonical ``repo_id`` values already in corpus.
    :param github_token: GitHub token for GraphQL API authentication.
    :param graphql_fn: Callable executing GraphQL queries (injectable for testing).
    """
    parsed_items: list[tuple[ParsedCandidate, tuple[str, str]]] = []
    rejected: list[RejectedCandidate] = []

    for issue in issues:
        for candidate in extract_candidates_from_issue(issue):
            if candidate.target is None:
                rejected.append(
                    RejectedCandidate(
                        issue_number=candidate.issue_number,
                        author_login=candidate.author_login,
                        raw_input=candidate.raw_input,
                        reason="invalid or missing GitHub repository URL",
                    )
                )
                continue
            parsed_items.append((candidate, candidate.target))

    collected_at = datetime.now(timezone.utc).isoformat()
    accepted: list[AcceptedCandidate] = []
    seen_in_batch: set[str] = set()
    api_points = 0

    for offset in range(0, len(parsed_items), BATCH_SIZE):
        chunk = parsed_items[offset : offset + BATCH_SIZE]
        query = build_batched_repo_query([target for _, target in chunk])
        data = graphql_fn(github_token, query)
        api_points += _as_int(_as_dict(data.get("rateLimit")).get("cost"), 1)

        for idx, (candidate, (owner, name)) in enumerate(chunk):
            raw_node = data.get(f"r{idx}")
            node = _as_dict(raw_node) if isinstance(raw_node, dict) else None
            rejection = classify_rejection_reason(node)
            if rejection is not None:
                rejected.append(
                    RejectedCandidate(
                        issue_number=candidate.issue_number,
                        author_login=candidate.author_login,
                        raw_input=f"{owner}/{name}",
                        reason=rejection,
                    )
                )
                continue

            assert node is not None
            canonical_id = _as_str(node.get("nameWithOwner"))
            canonical_key = canonical_id.lower()
            dup_reason = (
                "duplicate (already in corpus)"
                if canonical_key in existing_repo_ids
                else ("duplicate within current batch" if canonical_key in seen_in_batch else None)
            )
            if dup_reason is not None:
                rejected.append(
                    RejectedCandidate(
                        issue_number=candidate.issue_number,
                        author_login=candidate.author_login,
                        raw_input=canonical_id,
                        reason=dup_reason,
                    )
                )
                continue

            seen_in_batch.add(canonical_key)
            record = build_corpus.normalize_repo_record(node, assign_stratum(node), collected_at)
            accepted.append(
                AcceptedCandidate(
                    issue_number=candidate.issue_number,
                    author_login=candidate.author_login,
                    record=record,
                )
            )

    return accepted, rejected, api_points


def _count_strata(records: list[JsonDict]) -> dict[str, int]:
    strata_counts: dict[str, int] = {}
    for rec in records:
        key = f"{_as_str(rec.get('stratum_language'))}:{_as_str(rec.get('era_cohort'))}"
        strata_counts[key] = strata_counts.get(key, 0) + 1
    return strata_counts


def update_total_sample(total_sample_path: Path, accepted: list[AcceptedCandidate]) -> JsonDict:
    """Deterministically append accepted repos to ``samples/total_sample.json``.

    :param total_sample_path: Path to ``samples/total_sample.json``.
    :param accepted: Newly accepted repository candidates from this cycle.
    """
    existing_repos: list[JsonDict] = []
    seen_lower: set[str] = set()
    if total_sample_path.exists():
        payload = _as_dict(cast(object, json.loads(total_sample_path.read_text(encoding="utf-8"))))
        for item in _as_list(payload.get("repos")):
            rec = _as_dict(item)
            rid = _as_str(rec.get("repo_id")).strip()
            if rid and rid.lower() not in seen_lower:
                seen_lower.add(rid.lower())
                existing_repos.append(rec)

    for candidate in accepted:
        rid = _as_str(candidate.record.get("repo_id")).strip()
        if rid and rid.lower() not in seen_lower:
            seen_lower.add(rid.lower())
            existing_repos.append(candidate.record)

    repo_ids = [_as_str(rec.get("repo_id")) for rec in existing_repos]
    updated_payload: JsonDict = {
        "total_sample_id": "total_sample_additions",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "total_repos": len(existing_repos),
        "total_sample_sha256": freeze_base_sample.compute_base_sample_sha256(repo_ids),
        "strata_counts": _count_strata(existing_repos),
        "repos": existing_repos,
    }
    total_sample_path.parent.mkdir(parents=True, exist_ok=True)
    _ = total_sample_path.write_text(json.dumps(updated_payload, indent=2) + "\n", encoding="utf-8")
    return updated_payload


def write_delta_manifest(delta_manifest_path: Path, accepted: list[AcceptedCandidate]) -> Path:
    """Write ``warehouse/delta_corpus_manifest.json`` for newly accepted candidates.

    :param delta_manifest_path: Output path for the delta corpus manifest JSON.
    :param accepted: Newly accepted repository candidates from this cycle.
    """
    records = [c.record for c in accepted]
    payload: JsonDict = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_requested": len(records),
        "total_selected": len(records),
        "strata_counts": _count_strata(records),
        "repos": records,
    }
    delta_manifest_path.parent.mkdir(parents=True, exist_ok=True)
    _ = delta_manifest_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return delta_manifest_path


def render_staged_issue_body(
    cycle_tag: str,
    accepted: list[AcceptedCandidate],
    rejected: list[RejectedCandidate],
    total_sample_sha256: str,
    api_points_used: int,
) -> str:
    """Render Markdown summary tables for the ``staged-repo-requests`` issue.

    :param cycle_tag: Monthly cycle identifier in ``YYYY-MM`` format.
    :param accepted: Accepted repository candidates for this cycle.
    :param rejected: Rejected repository candidates for this cycle.
    :param total_sample_sha256: Deterministic SHA-256 checksum of ``samples/total_sample.json``.
    :param api_points_used: Total GitHub GraphQL points spent during validation.
    """
    lines = [
        f"## Staged Repository Requests ({cycle_tag})",
        "",
        f"- **Accepted:** {len(accepted)}",
        f"- **Rejected:** {len(rejected)}",
        f"- **GraphQL points used:** {api_points_used}",
        f"- **`total_sample_sha256`:** `{total_sample_sha256}`",
        "",
        "### Accepted Repositories",
        "",
    ]
    if accepted:
        lines.extend(
            ["| Repository | Language | Stars | Requested By | Source Issue |", "| --- | --- | ---: | --- | --- |"]
        )
        for c in accepted:
            rid = _as_str(c.record.get("repo_id"))
            lang = _as_str(c.record.get("primary_language"), "Unknown")
            stars = _as_int(c.record.get("stargazer_count"))
            lines.append(f"| `{rid}` | {lang} | {stars:,} | @{c.author_login} | #{c.issue_number} |")
    else:
        lines.append("_No new repositories accepted in this cycle._")

    lines.extend(["", "### Rejected Repositories", ""])
    if rejected:
        lines.extend(["| Input | Reason | Requested By | Source Issue |", "| --- | --- | --- | --- |"])
        for r in rejected:
            lines.append(f"| `{r.raw_input}` | {r.reason} | @{r.author_login} | #{r.issue_number} |")
    else:
        lines.append("_No repositories rejected in this cycle._")

    body = "\n".join(lines) + "\n"
    if len(body) <= MAX_GITHUB_BODY_CHARS:
        return body
    suffix = "\n\n_Output truncated to stay within GitHub issue body limit._\n"
    return body[: MAX_GITHUB_BODY_CHARS - len(suffix)].rstrip() + suffix


def verify_staging_invariants(
    fetched_issues: list[RepoRequestIssue],
    accepted: list[AcceptedCandidate],
    rejected: list[RejectedCandidate],
    base_sample_path: Path,
    total_sample_path: Path,
    delta_manifest_path: Path,
) -> None:
    """Assert 100% candidate accounting and zero base-sample overlap before closing issues.

    :param fetched_issues: All open ``repo-request`` issues fetched in this run.
    :param accepted: Accepted repository candidates.
    :param rejected: Rejected repository candidates.
    :param base_sample_path: Path to frozen ``samples/base_sample.json``.
    :param total_sample_path: Path to ``samples/total_sample.json``.
    :param delta_manifest_path: Path to ``warehouse/delta_corpus_manifest.json``.
    """
    expected_counts = {issue.number: len(extract_candidates_from_issue(issue)) for issue in fetched_issues}
    actual_counts: dict[int, int] = {}
    for c in accepted:
        actual_counts[c.issue_number] = actual_counts.get(c.issue_number, 0) + 1
    for r in rejected:
        actual_counts[r.issue_number] = actual_counts.get(r.issue_number, 0) + 1

    if actual_counts != expected_counts:
        raise AssertionError(f"Unaccounted repo-request candidates: expected={expected_counts}, actual={actual_counts}")

    base_ids, _ = freeze_base_sample.load_base_sample_ids(base_sample_path)
    base_lower = {rid.lower() for rid in base_ids}
    accepted_ids = {_as_str(c.record.get("repo_id")).lower() for c in accepted}
    if accepted_ids & base_lower:
        raise AssertionError(f"Accepted repo(s) overlap base_sample.json: {sorted(accepted_ids & base_lower)}")

    if accepted:
        total_ids, _ = freeze_base_sample.load_base_sample_ids(total_sample_path)
        total_lower = {rid.lower() for rid in total_ids}
        if not accepted_ids.issubset(total_lower):
            raise AssertionError("Not all accepted repos persisted to samples/total_sample.json")
        delta_ids, _ = freeze_base_sample.load_base_sample_ids(delta_manifest_path)
        delta_lower = {rid.lower() for rid in delta_ids}
        if accepted_ids != delta_lower:
            raise AssertionError("delta_corpus_manifest.json does not match accepted repos")


def upsert_staged_issue(
    repo_slug: str,
    github_token: str,
    cycle_tag: str,
    body: str,
    rest_fn: RestRequestFn = _default_rest_request,
) -> tuple[int, str]:
    """Create or update the open ``staged-repo-requests`` issue for ``cycle_tag``.

    :param repo_slug: Target GitHub repository in ``owner/repo`` format.
    :param github_token: GitHub token for REST API authentication.
    :param cycle_tag: Monthly cycle identifier in ``YYYY-MM`` format.
    :param body: Rendered Markdown body for the staged issue.
    :param rest_fn: Callable executing REST requests (injectable for testing).
    """
    title = f"Staged Repo Requests ({cycle_tag})"
    existing = fetch_open_repo_requests(repo_slug, github_token, rest_fn=rest_fn, label=STAGED_LABEL)
    for issue in existing:
        if issue.title == title:
            url = f"{GITHUB_API_BASE}/repos/{repo_slug}/issues/{issue.number}"
            updated = _as_dict(rest_fn("PATCH", url, github_token, {"body": body}))
            return issue.number, _as_str(updated.get("html_url"), issue.html_url)

    url = f"{GITHUB_API_BASE}/repos/{repo_slug}/issues"
    created = _as_dict(rest_fn("POST", url, github_token, {"title": title, "body": body, "labels": [STAGED_LABEL]}))
    return _as_int(created.get("number")), _as_str(created.get("html_url"))


def close_processed_issues(
    repo_slug: str,
    github_token: str,
    staged_issue_number: int,
    accepted: list[AcceptedCandidate],
    rejected: list[RejectedCandidate],
    rest_fn: RestRequestFn = _default_rest_request,
) -> None:
    """Comment on and close each processed ``repo-request`` issue.

    :param repo_slug: Target GitHub repository in ``owner/repo`` format.
    :param github_token: GitHub token for REST API authentication.
    :param staged_issue_number: Issue number of the ``staged-repo-requests`` summary issue.
    :param accepted: Accepted repository candidates.
    :param rejected: Rejected repository candidates.
    :param rest_fn: Callable executing REST requests (injectable for testing).
    """
    by_issue: dict[int, tuple[list[AcceptedCandidate], list[RejectedCandidate]]] = {}
    for c in accepted:
        by_issue.setdefault(c.issue_number, ([], []))[0].append(c)
    for r in rejected:
        by_issue.setdefault(r.issue_number, ([], []))[1].append(r)

    for issue_number, (acc_list, rej_list) in sorted(by_issue.items()):
        if len(acc_list) == 1 and not rej_list:
            rid = _as_str(acc_list[0].record.get("repo_id"))
            comment = f"Accepted and staged in #{staged_issue_number} (`{rid}`). Closing request."
            state_reason = "completed"
        elif len(rej_list) == 1 and not acc_list:
            comment = (
                f"Rejected in #{staged_issue_number} (`{rej_list[0].raw_input}`): "
                f"{rej_list[0].reason}. Closing request."
            )
            state_reason = "not_planned"
        else:
            comment = (
                f"Processed bulk request in #{staged_issue_number}: "
                f"{len(acc_list)} accepted, {len(rej_list)} rejected. Closing request."
            )
            state_reason = "completed" if acc_list else "not_planned"

        _ = rest_fn(
            "POST",
            f"{GITHUB_API_BASE}/repos/{repo_slug}/issues/{issue_number}/comments",
            github_token,
            {"body": comment},
        )
        _ = rest_fn(
            "PATCH",
            f"{GITHUB_API_BASE}/repos/{repo_slug}/issues/{issue_number}",
            github_token,
            {"state": "closed", "state_reason": state_reason},
        )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for monthly ``repo-request`` ingestion.

    :param argv: Optional argument list (defaults to ``sys.argv[1:]``).
    """
    parser = argparse.ArgumentParser(description="Validate and stage repo-request GitHub issues.")
    _ = parser.add_argument("--repo", type=str, default=os.getenv("GITHUB_REPOSITORY", "AsifSayyed/theseus-dockyard"))
    _ = parser.add_argument("--base-sample", type=Path, default=Path("samples/base_sample.json"))
    _ = parser.add_argument("--total-sample", type=Path, default=Path("samples/total_sample.json"))
    _ = parser.add_argument("--delta-manifest", type=Path, default=Path("warehouse/delta_corpus_manifest.json"))
    _ = parser.add_argument("--corpus-manifest", type=Path, default=Path("warehouse/corpus_manifest.json"))
    _ = parser.add_argument("--warehouse-parquet", type=Path, default=Path("warehouse/base/repos_metadata.parquet"))
    _ = parser.add_argument("--summary-out", type=Path, default=Path("warehouse/ingest_summary.json"))
    _ = parser.add_argument("--dry-run", action="store_true")
    _ = parser.add_argument("--apply-github", action="store_true", help="Create staged issue and close processed ones.")
    return parser.parse_args(argv)


def main() -> int:
    """Run monthly ``repo-request`` validation and staging."""
    _ = load_dotenv()
    args = parse_args()
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if not token:
        print("[FAIL] GITHUB_TOKEN is not set in environment or .env", file=sys.stderr)
        return 1

    repo_slug = _as_str(cast(object, args.repo))
    base_sample = cast(Path, args.base_sample)
    total_sample = cast(Path, args.total_sample)
    delta_manifest = cast(Path, args.delta_manifest)
    corpus_manifest = cast(Path, args.corpus_manifest)
    warehouse_parquet = cast(Path, args.warehouse_parquet)
    summary_out = cast(Path, args.summary_out)
    dry_run = bool(cast(object, args.dry_run))
    apply_github = bool(cast(object, args.apply_github))

    issues = fetch_open_repo_requests(repo_slug, token)
    existing_ids = load_existing_repo_ids(
        base_sample_path=base_sample,
        total_sample_path=total_sample,
        corpus_manifest_path=corpus_manifest,
        warehouse_parquet_path=warehouse_parquet,
    )
    accepted, rejected, api_points = validate_repo_requests(issues, existing_ids, token)

    cycle_tag = datetime.now(timezone.utc).strftime("%Y-%m")
    total_sha = ""
    if not dry_run:
        updated_total = update_total_sample(total_sample, accepted)
        total_sha = _as_str(updated_total.get("total_sample_sha256"))
        _ = write_delta_manifest(delta_manifest, accepted)
        verify_staging_invariants(issues, accepted, rejected, base_sample, total_sample, delta_manifest)

    body = render_staged_issue_body(cycle_tag, accepted, rejected, total_sha or "dry-run", api_points)
    staged_num = 0
    staged_url = ""
    if not dry_run and apply_github and (accepted or rejected):
        staged_num, staged_url = upsert_staged_issue(repo_slug, token, cycle_tag, body)
        if staged_num <= 0:
            raise RuntimeError("Failed to create/update staged-repo-requests issue")
        close_processed_issues(repo_slug, token, staged_num, accepted, rejected)

    summary_out.parent.mkdir(parents=True, exist_ok=True)
    _ = summary_out.write_text(
        json.dumps(
            {
                "cycle": cycle_tag,
                "fetched": len(issues),
                "accepted": len(accepted),
                "rejected": len(rejected),
                "api_points": api_points,
                "total_sample_sha256": total_sha,
                "staged_issue_number": staged_num,
                "staged_issue_url": staged_url,
                "staged_body": body,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    print(
        f"[OK]   Ingested {len(issues)} repo-request issue(s): "
        f"{len(accepted)} accepted, {len(rejected)} rejected ({api_points} GraphQL points)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

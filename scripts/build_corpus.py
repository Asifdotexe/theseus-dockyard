"""Discover and stratify repositories via GitHub GraphQL into a manifest and Parquet table."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, cast

import duckdb
from dotenv import load_dotenv

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
MAX_DISK_USAGE_KB = 500_000
ACTIVE_PUSH_DAYS = 90
EXCLUDED_TOPICS = frozenset({"awesome-list", "roadmap", "interview"})

JsonDict = dict[str, object]
GraphQLQueryFn = Callable[[str, str, str | None], JsonDict]

# (stratum_language, era_cohort, github_search_qualifiers, baseline_300_count)
STRATA_SPEC: tuple[tuple[str, str, str, int], ...] = (
    ("python", "pre_2018", "language:Python created:<=2018-12-31", 25),
    ("python", "2019_2022", "language:Python created:2019-01-01..2022-12-31", 25),
    ("python", "2023_2026", "language:Python created:>=2023-01-01", 25),
    ("typescript_js", "pre_2018", "language:TypeScript language:JavaScript created:<=2018-12-31", 25),
    ("typescript_js", "2019_2022", "language:TypeScript language:JavaScript created:2019-01-01..2022-12-31", 25),
    ("typescript_js", "2023_2026", "language:TypeScript language:JavaScript created:>=2023-01-01", 25),
    ("rust", "pre_2018", "language:Rust created:<=2018-12-31", 15),
    ("rust", "2019_2022", "language:Rust created:2019-01-01..2022-12-31", 20),
    ("rust", "2023_2026", "language:Rust created:>=2023-01-01", 25),
    ("go", "pre_2018", "language:Go created:<=2018-12-31", 20),
    ("go", "2019_2022", "language:Go created:2019-01-01..2022-12-31", 20),
    ("go", "2023_2026", "language:Go created:>=2023-01-01", 20),
    ("systems", "pre_2018", "language:C language:C++ language:Java created:<=2018-12-31", 15),
    ("systems", "2019_2022", "language:C language:C++ language:Java created:2019-01-01..2022-12-31", 10),
    ("systems", "2023_2026", "language:C language:C++ language:Java created:>=2023-01-01", 5),
)

GRAPHQL_SEARCH_QUERY = """
query($searchQuery: String!, $cursor: String) {
  rateLimit {
    cost
    remaining
  }
  search(query: $searchQuery, type: REPOSITORY, first: 50, after: $cursor) {
    pageInfo {
      hasNextPage
      endCursor
    }
    nodes {
      ... on Repository {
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
      }
    }
  }
}
"""


@dataclass(frozen=True)
class StratumQuota:
    """Target quota and search definition for one Language x Era stratum."""

    stratum_language: str
    era_cohort: str
    search_qualifiers: str
    target_count: int


def _as_dict(value: object) -> JsonDict:
    return cast(JsonDict, value) if isinstance(value, dict) else {}


def _as_list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _as_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _as_opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _as_int(value: object, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _extract_topics(node: JsonDict) -> list[str]:
    topic_nodes = _as_list(_as_dict(node.get("repositoryTopics")).get("nodes"))
    topics: set[str] = set()
    for item in topic_nodes:
        topic_name = _as_str(_as_dict(_as_dict(item).get("topic")).get("name")).strip().lower()
        if topic_name:
            topics.add(topic_name)
    return sorted(topics)


def scale_strata(total_repos: int) -> list[StratumQuota]:
    """Scale the 300-repo stratification matrix proportionally to ``total_repos``.

    Uses Hamilton (largest-remainder) rounding so bucket counts sum to ``total_repos``.

    :param total_repos: Total desired corpus size (for example ``300`` or ``1000``).
    """
    if total_repos <= 0:
        raise ValueError("total_repos must be positive")
    baseline_total = sum(item[3] for item in STRATA_SPEC)
    exact_shares = [(item, (item[3] * total_repos) / baseline_total) for item in STRATA_SPEC]
    floors = [int(share) for _, share in exact_shares]
    remainder = total_repos - sum(floors)
    ranked_indices = sorted(
        range(len(exact_shares)),
        key=lambda idx: exact_shares[idx][1] - floors[idx],
        reverse=True,
    )
    for idx in ranked_indices[:remainder]:
        floors[idx] += 1

    return [
        StratumQuota(
            stratum_language=item[0],
            era_cohort=item[1],
            search_qualifiers=item[2],
            target_count=floors[idx],
        )
        for idx, (item, _) in enumerate(exact_shares)
    ]


def execute_graphql_query(github_token: str, search_query: str, cursor: str | None) -> JsonDict:
    """Execute one GitHub GraphQL search request and return the parsed JSON payload.

    :param github_token: GitHub personal access token.
    :param search_query: GitHub repository search query string.
    :param cursor: Optional GraphQL pagination cursor.
    """
    payload = json.dumps(
        {
            "query": GRAPHQL_SEARCH_QUERY,
            "variables": {"searchQuery": search_query, "cursor": cursor},
        }
    ).encode("utf-8")
    for attempt in range(3):
        request = urllib.request.Request(
            GITHUB_GRAPHQL_URL,
            data=payload,
            headers={
                "Authorization": f"Bearer {github_token}",
                "Content-Type": "application/json",
                "Accept": "application/vnd.github+json",
                "User-Agent": "theseus-dockyard-corpus",
            },
            method="POST",
        )
        try:
            with cast(BinaryIO, urllib.request.urlopen(request, timeout=30)) as response:
                raw_text = response.read().decode("utf-8")
            parsed = cast(JsonDict, json.loads(raw_text))
            if parsed.get("errors"):
                raise RuntimeError(f"GitHub GraphQL error: {parsed['errors']}")
            return _as_dict(parsed.get("data"))
        except urllib.error.HTTPError as http_err:
            if http_err.code in {502, 503, 504} and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    raise RuntimeError("Unreachable GraphQL retry exit")


def is_eligible_repo(node: JsonDict, active_cutoff: datetime) -> bool:
    """Check whether a raw GraphQL Repository node passes all corpus inclusion filters.

    :param node: Raw GraphQL repository node dictionary.
    :param active_cutoff: Earliest allowed ``pushedAt`` UTC timestamp.
    """
    if not node or not _as_str(node.get("nameWithOwner")):
        return False
    if node.get("isFork") or node.get("isArchived") or node.get("isMirror") or node.get("isDisabled"):
        return False
    if node.get("primaryLanguage") is None:
        return False
    disk_usage = node.get("diskUsage")
    if not isinstance(disk_usage, int) or isinstance(disk_usage, bool) or disk_usage > MAX_DISK_USAGE_KB:
        return False

    pushed_raw = _as_str(node.get("pushedAt"))
    if not pushed_raw:
        return False
    pushed_dt = datetime.fromisoformat(pushed_raw.replace("Z", "+00:00"))
    if pushed_dt < active_cutoff:
        return False

    return not (set(_extract_topics(node)) & EXCLUDED_TOPICS)


def normalize_repo_record(
    node: JsonDict,
    stratum: StratumQuota,
    collected_at: str,
) -> JsonDict:
    """Convert a GraphQL Repository node into the flat ``repos_metadata`` record.

    :param node: Filtered GraphQL repository node dictionary.
    :param stratum: Stratum quota metadata assigned to this repository.
    :param collected_at: ISO-8601 UTC timestamp string for provenance.
    """
    license_info = _as_dict(node.get("licenseInfo"))
    default_branch_ref = _as_dict(node.get("defaultBranchRef"))
    primary_language = _as_dict(node.get("primaryLanguage"))
    latest_release = _as_dict(node.get("latestRelease"))
    watchers_info = _as_dict(node.get("watchers"))

    return {
        "repo_id": _as_str(node.get("nameWithOwner")),
        "url": _as_str(node.get("url")),
        "default_branch": _as_str(default_branch_ref.get("name"), "main"),
        "spdx_id": _as_str(license_info.get("spdxId"), "NOASSERTION"),
        "license_name": _as_str(license_info.get("name"), "Unknown"),
        "primary_language": _as_str(primary_language.get("name")),
        "era_cohort": stratum.era_cohort,
        "stratum_language": stratum.stratum_language,
        "created_at": _as_str(node.get("createdAt")),
        "pushed_at": _as_str(node.get("pushedAt")),
        "stargazer_count": _as_int(node.get("stargazerCount")),
        "fork_count": _as_int(node.get("forkCount")),
        "watchers_count": _as_int(watchers_info.get("totalCount")),
        "is_fork": bool(node.get("isFork")),
        "is_archived": bool(node.get("isArchived")),
        "is_mirror": bool(node.get("isMirror")),
        "disk_usage_kb": _as_int(node.get("diskUsage")),
        "topics": _extract_topics(node),
        "latest_release_tag": _as_opt_str(latest_release.get("tagName")),
        "latest_release_at": _as_opt_str(latest_release.get("publishedAt")),
        "description": _as_str(node.get("description"))[:300],
        "collected_at": collected_at,
    }


def save_metadata_cache(cache_db_path: Path, records: list[JsonDict]) -> None:
    """Persist discovered repository metadata into the local SQLite cache.

    :param cache_db_path: Path to ``metadata_cache.db``.
    :param records: Normalized repository metadata records.
    """
    cache_db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(cache_db_path) as connection:
        _ = connection.execute(
            """
            CREATE TABLE IF NOT EXISTS repo_metadata_cache (
                repo_id TEXT PRIMARY KEY,
                pushed_at TEXT NOT NULL,
                collected_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )
            """
        )
        _ = connection.executemany(
            """
            INSERT OR REPLACE INTO repo_metadata_cache (repo_id, pushed_at, collected_at, payload_json)
            VALUES (?, ?, ?, ?)
            """,
            [
                (_as_str(r.get("repo_id")), _as_str(r.get("pushed_at")), _as_str(r.get("collected_at")), json.dumps(r))
                for r in records
            ],
        )


def write_outputs(
    output_dir: Path,
    records: list[JsonDict],
    api_points_used: int,
    total_requested: int,
    collected_at: str,
) -> tuple[Path, Path]:
    """Write ``corpus_manifest.json`` and Zstd-compressed ``repos_metadata.parquet``.

    :param output_dir: Directory where manifest and Parquet files will be written.
    :param records: Selected stratified repository metadata records.
    :param api_points_used: Total GitHub GraphQL points spent during discovery.
    :param total_requested: Requested corpus size (e.g., ``300``).
    :param collected_at: ISO-8601 UTC timestamp string.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "corpus_manifest.json"
    parquet_path = output_dir / "repos_metadata.parquet"

    strata_counts: dict[str, int] = {}
    for record in records:
        key = f"{_as_str(record.get('stratum_language'))}:{_as_str(record.get('era_cohort'))}"
        strata_counts[key] = strata_counts.get(key, 0) + 1

    manifest_payload = {
        "generated_at": collected_at,
        "total_requested": total_requested,
        "total_selected": len(records),
        "api_points_used": api_points_used,
        "strata_counts": strata_counts,
        "repos": records,
    }
    _ = manifest_path.write_text(json.dumps(manifest_payload, indent=2), encoding="utf-8")

    with duckdb.connect() as connection:
        _ = connection.execute(
            f"CREATE TEMP TABLE repos_raw AS SELECT * FROM read_json_auto('{manifest_path.as_posix()}')"
        )
        _ = connection.execute(
            f"""
            COPY (
                SELECT
                    r.repo_id::VARCHAR AS repo_id,
                    r.url::VARCHAR AS url,
                    r.default_branch::VARCHAR AS default_branch,
                    r.spdx_id::VARCHAR AS spdx_id,
                    r.license_name::VARCHAR AS license_name,
                    r.primary_language::VARCHAR AS primary_language,
                    r.era_cohort::VARCHAR AS era_cohort,
                    r.stratum_language::VARCHAR AS stratum_language,
                    r.created_at::VARCHAR AS created_at,
                    r.pushed_at::VARCHAR AS pushed_at,
                    r.stargazer_count::BIGINT AS stargazer_count,
                    r.fork_count::BIGINT AS fork_count,
                    r.watchers_count::BIGINT AS watchers_count,
                    r.is_fork::BOOLEAN AS is_fork,
                    r.is_archived::BOOLEAN AS is_archived,
                    r.is_mirror::BOOLEAN AS is_mirror,
                    r.disk_usage_kb::BIGINT AS disk_usage_kb,
                    r.topics::VARCHAR[] AS topics,
                    r.latest_release_tag::VARCHAR AS latest_release_tag,
                    r.latest_release_at::VARCHAR AS latest_release_at,
                    r.description::VARCHAR AS description,
                    r.collected_at::VARCHAR AS collected_at
                FROM (SELECT UNNEST(repos) AS r FROM repos_raw)
            ) TO '{parquet_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )

    return manifest_path, parquet_path


def _load_seed_records(
    seed_manifest_path: Path | None,
    extra_manifest_paths: list[Path] | None = None,
) -> tuple[list[JsonDict], set[str], dict[tuple[str, str], int]]:
    paths: list[Path] = []
    if seed_manifest_path is not None and seed_manifest_path.exists():
        paths.append(seed_manifest_path)
    for extra in extra_manifest_paths or []:
        if extra.exists():
            paths.append(extra)
    if not paths:
        return [], set(), {}
    seed_records: list[JsonDict] = []
    seen_repo_ids: set[str] = set()
    seed_counts: dict[tuple[str, str], int] = {}
    for path in paths:
        payload = _as_dict(cast(object, json.loads(path.read_text(encoding="utf-8"))))
        for raw_item in _as_list(payload.get("repos")):
            record = _as_dict(raw_item)
            repo_id = _as_str(record.get("repo_id"))
            if not repo_id or repo_id in seen_repo_ids:
                continue
            seen_repo_ids.add(repo_id)
            seed_records.append(record)
            key = (_as_str(record.get("stratum_language")), _as_str(record.get("era_cohort")))
            if key[0] and key[1]:
                seed_counts[key] = seed_counts.get(key, 0) + 1
    return seed_records, seen_repo_ids, seed_counts


def build_corpus(
    github_token: str,
    total_repos: int = 300,
    output_dir: Path | None = None,
    dry_run: bool = False,
    query_fn: GraphQLQueryFn = execute_graphql_query,
    seed_manifest_path: Path | None = None,
    extra_manifest_paths: list[Path] | None = None,
) -> tuple[list[JsonDict], int]:
    """Discover a stratified repository corpus and optionally persist outputs.

    :param github_token: GitHub personal access token for GraphQL API calls.
    :param total_repos: Target total repository count (default ``300``).
    :param output_dir: Target output directory for manifest, Parquet, and cache DB.
    :param dry_run: When ``True``, skip writing manifest/Parquet/cache files to disk.
    :param query_fn: Callable executing GraphQL queries (injectable for testing).
    :param seed_manifest_path: Optional existing ``corpus_manifest.json`` to preserve and expand.
    :param extra_manifest_paths: Optional additional sample/manifest JSONs to union into the seed.
    """
    resolved_output_dir = output_dir or Path("warehouse")
    now_utc = datetime.now(timezone.utc)
    collected_at = now_utc.isoformat()
    active_cutoff = now_utc - timedelta(days=ACTIVE_PUSH_DAYS)
    active_since_date = active_cutoff.strftime("%Y-%m-%d")

    strata = scale_strata(total_repos)
    selected_records, seen_repo_ids, seed_counts = _load_seed_records(
        seed_manifest_path, extra_manifest_paths=extra_manifest_paths
    )
    api_points_used = 0

    for stratum in strata:
        stratum_key = (stratum.stratum_language, stratum.era_cohort)
        remaining_target = max(0, stratum.target_count - seed_counts.get(stratum_key, 0))
        if remaining_target == 0:
            continue
        star_thresholds = (1000, 500) if stratum.era_cohort == "2023_2026" else (1000,)
        stratum_records: list[JsonDict] = []

        for min_stars in star_thresholds:
            if len(stratum_records) >= remaining_target:
                break
            search_query = (
                f"{stratum.search_qualifiers} fork:false archived:false "
                f"stars:>={min_stars} pushed:>={active_since_date} sort:stars-desc"
            )
            cursor: str | None = None
            for _page in range(3):
                if len(stratum_records) >= remaining_target:
                    break
                data = query_fn(github_token, search_query, cursor)
                api_points_used += _as_int(_as_dict(data.get("rateLimit")).get("cost"), 1)
                search_block = _as_dict(data.get("search"))
                for raw_node in _as_list(search_block.get("nodes")):
                    node = _as_dict(raw_node)
                    if not is_eligible_repo(node, active_cutoff):
                        continue
                    repo_id = _as_str(node.get("nameWithOwner"))
                    if repo_id in seen_repo_ids:
                        continue
                    seen_repo_ids.add(repo_id)
                    stratum_records.append(normalize_repo_record(node, stratum, collected_at))
                    if len(stratum_records) >= remaining_target:
                        break
                page_info = _as_dict(search_block.get("pageInfo"))
                if not page_info.get("hasNextPage"):
                    break
                cursor = _as_opt_str(page_info.get("endCursor"))

        selected_records.extend(stratum_records)

    if not dry_run:
        save_metadata_cache(resolved_output_dir / "metadata_cache.db", selected_records)
        _ = write_outputs(resolved_output_dir, selected_records, api_points_used, total_repos, collected_at)

    return selected_records, api_points_used


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for corpus discovery.

    :param argv: Optional argument list (defaults to ``sys.argv[1:]``).
    """
    parser = argparse.ArgumentParser(description="Build stratified GitHub repository corpus via GraphQL.")
    _ = parser.add_argument("--total-repos", type=int, default=300, help="Total repos to sample (default: 300).")
    _ = parser.add_argument("--output-dir", type=Path, default=Path("warehouse"), help="Output directory.")
    _ = parser.add_argument("--dry-run", action="store_true", help="Query and report counts without writing files.")
    _ = parser.add_argument(
        "--seed-manifest",
        type=Path,
        default=None,
        help="Optional existing corpus_manifest.json to preserve and expand up to --total-repos.",
    )
    _ = parser.add_argument(
        "--extra-manifest",
        type=Path,
        action="append",
        default=[],
        help="Additional sample/manifest JSON(s) to union into the corpus.",
    )
    return parser.parse_args(argv)


def main() -> int:
    """Run corpus discovery CLI and print a summary."""
    _ = load_dotenv()
    args = parse_args()
    github_token = os.getenv("GITHUB_TOKEN", "").strip()
    if not github_token:
        print("[FAIL] GITHUB_TOKEN is not set in environment or .env", file=sys.stderr)
        return 1

    total_repos = _as_int(cast(object, args.total_repos), 300)
    output_dir = cast(Path, args.output_dir)
    dry_run = bool(cast(object, args.dry_run))
    seed_manifest = cast(Path | None, args.seed_manifest)
    extra_manifests = cast(list[Path], args.extra_manifest)

    try:
        records, api_points_used = build_corpus(
            github_token=github_token,
            total_repos=total_repos,
            output_dir=output_dir,
            dry_run=dry_run,
            seed_manifest_path=seed_manifest,
            extra_manifest_paths=extra_manifests,
        )
    except (urllib.error.URLError, RuntimeError, ValueError) as error:
        print(f"[FAIL] Corpus discovery failed: {error}", file=sys.stderr)
        return 1

    mode = "DRY RUN" if dry_run else f"Wrote {output_dir}"
    print(f"[OK]   {mode}: selected {len(records)}/{total_repos} repos using {api_points_used} GraphQL points.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

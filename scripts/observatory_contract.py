"""Machine-readable data contracts and strict runtime validators for Observatory JSONs."""

from __future__ import annotations

import json
import math
from typing import cast

JsonDict = dict[str, object]

INDEX_MAX_BYTES = 1_500_000
TELEMETRY_MAX_BYTES = 200_000


class ContractValidationError(ValueError):
    """Raised when an exported Observatory JSON payload violates the data contract."""


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _require_dict(obj: object, path: str) -> JsonDict:
    if not isinstance(obj, dict):
        raise ContractValidationError(f"{path}: expected dict, got {type(obj).__name__}")
    return cast(JsonDict, obj)


def _require_list(obj: object, path: str) -> list[object]:
    if not isinstance(obj, list):
        raise ContractValidationError(f"{path}: expected list, got {type(obj).__name__}")
    return cast(list[object], obj)


def _require_keys(d: JsonDict, keys: tuple[str, ...], path: str) -> None:
    missing = [k for k in keys if k not in d]
    if missing:
        raise ContractValidationError(f"{path}: missing required keys {missing}")


def _require_str(d: JsonDict, key: str, path: str) -> str:
    val = d.get(key)
    if not isinstance(val, str):
        raise ContractValidationError(f"{path}.{key}: expected str, got {type(val).__name__}")
    return val


def _require_int(d: JsonDict, key: str, path: str) -> int:
    val = d.get(key)
    if not _is_int(val):
        raise ContractValidationError(f"{path}.{key}: expected int, got {type(val).__name__}")
    return cast(int, val)


def _require_num(d: JsonDict, key: str, path: str) -> float:
    val = d.get(key)
    if not _is_num(val):
        raise ContractValidationError(f"{path}.{key}: expected number, got {type(val).__name__}")
    fval = float(cast(int | float, val))
    if not math.isfinite(fval):
        raise ContractValidationError(f"{path}.{key}: non-finite number {fval}")
    return fval


def _require_bool(d: JsonDict, key: str, path: str) -> bool:
    val = d.get(key)
    if not isinstance(val, bool):
        raise ContractValidationError(f"{path}.{key}: expected bool, got {type(val).__name__}")
    return val


def validate_no_nan_or_inf(obj: object, path: str = "$") -> None:
    """Recursively reject NaN, Infinity, or -Infinity in any JSON structure."""
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ContractValidationError(f"{path}: non-finite float {obj}")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            validate_no_nan_or_inf(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            validate_no_nan_or_inf(item, f"{path}[{idx}]")


def serialized_size_bytes(payload: JsonDict) -> int:
    """Return compact UTF-8 JSON byte length of ``payload``."""
    return len(json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))


def validate_index_payload(payload: JsonDict, max_bytes: int = INDEX_MAX_BYTES) -> int:
    """Validate ``index.json`` against the Observatory contract and byte budget."""
    validate_no_nan_or_inf(payload, "index")
    _require_keys(
        payload,
        (
            "quarter",
            "corpus_summary",
            "macro_entropy",
            "by_category",
            "by_language",
            "effective_age_timeseries",
            "repos",
        ),
        "index",
    )
    _require_str(payload, "quarter", "index")

    summary = _require_dict(payload["corpus_summary"], "index.corpus_summary")
    _require_keys(summary, ("total_repos", "completed_repos", "partial_repos"), "index.corpus_summary")
    total_repos = _require_int(summary, "total_repos", "index.corpus_summary")
    completed = _require_int(summary, "completed_repos", "index.corpus_summary")
    partial = _require_int(summary, "partial_repos", "index.corpus_summary")
    if completed + partial != total_repos:
        raise ContractValidationError(
            f"index.corpus_summary: completed({completed}) + partial({partial}) != total_repos({total_repos})"
        )

    macro = _require_dict(payload["macro_entropy"], "index.macro_entropy")
    _require_keys(macro, ("overall_source", "pre_llm_vs_ai_era", "bulk_sensitivity"), "index.macro_entropy")
    _require_dict(payload["by_category"], "index.by_category")
    _require_dict(payload["by_language"], "index.by_language")
    _require_list(payload["effective_age_timeseries"], "index.effective_age_timeseries")

    repos = _require_list(payload["repos"], "index.repos")
    if len(repos) != total_repos:
        raise ContractValidationError(f"index.repos: len({len(repos)}) != total_repos({total_repos})")

    for idx, item in enumerate(repos):
        p = f"index.repos[{idx}]"
        row = _require_dict(item, p)
        _require_keys(
            row,
            (
                "repo_id",
                "slug",
                "scrape_status",
                "primary_language",
                "era_cohort",
                "spdx_id",
                "stargazer_count",
                "latest_snapshot",
                "latest_source_lines",
                "latest_mean_age_years",
                "months_captured",
                "latest_ai_share",
                "latest_bot_share",
            ),
            p,
        )
        _require_str(row, "repo_id", p)
        _require_str(row, "slug", p)
        _require_str(row, "scrape_status", p)
        _require_int(row, "stargazer_count", p)
        _require_int(row, "latest_source_lines", p)
        _require_num(row, "latest_mean_age_years", p)
        _require_int(row, "months_captured", p)
        ai_share = _require_num(row, "latest_ai_share", p)
        bot_share = _require_num(row, "latest_bot_share", p)
        if not (0.0 <= ai_share <= 100.0):
            raise ContractValidationError(f"{p}.latest_ai_share: out of [0, 100] range ({ai_share})")
        if not (0.0 <= bot_share <= 100.0):
            raise ContractValidationError(f"{p}.latest_bot_share: out of [0, 100] range ({bot_share})")

    size = serialized_size_bytes(payload)
    if size > max_bytes:
        raise ContractValidationError(f"index.json byte budget exceeded: {size} > {max_bytes}")
    return size


def validate_telemetry_payload(payload: JsonDict, max_bytes: int = TELEMETRY_MAX_BYTES) -> int:
    """Validate ``telemetry.json`` against the Observatory contract and byte budget."""
    validate_no_nan_or_inf(payload, "telemetry")
    _require_keys(
        payload,
        (
            "window",
            "language_shifts",
            "bot_share_monthly",
            "bot_share_avg",
            "retention_by_size",
            "top_packages",
            "package_movers",
            "stack_migrations",
            "dependency_bloat",
            "hypotheses",
            "ai_telemetry",
        ),
        "telemetry",
    )

    win = _require_dict(payload["window"], "telemetry.window")
    _require_str(win, "prev_label", "telemetry.window")
    _require_str(win, "curr_label", "telemetry.window")
    _require_int(win, "matched_repos", "telemetry.window")

    for idx, item in enumerate(_require_list(payload["language_shifts"], "telemetry.language_shifts")):
        p = f"telemetry.language_shifts[{idx}]"
        row = _require_dict(item, p)
        _require_str(row, "language", p)
        _require_num(row, "share_prev", p)
        _require_num(row, "share_curr", p)
        _require_num(row, "delta_pp", p)
        _require_str(row, "outlier_note", p)

    for idx, item in enumerate(_require_list(payload["bot_share_monthly"], "telemetry.bot_share_monthly")):
        p = f"telemetry.bot_share_monthly[{idx}]"
        row = _require_dict(item, p)
        _require_str(row, "month", p)
        _require_num(row, "prev_pct", p)
        _require_num(row, "curr_pct", p)

    bot_avg = _require_dict(payload["bot_share_avg"], "telemetry.bot_share_avg")
    _require_num(bot_avg, "prev_avg", "telemetry.bot_share_avg")
    _require_num(bot_avg, "curr_avg", "telemetry.bot_share_avg")

    for idx, item in enumerate(_require_list(payload["retention_by_size"], "telemetry.retention_by_size")):
        p = f"telemetry.retention_by_size[{idx}]"
        row = _require_dict(item, p)
        _require_str(row, "tier", p)
        _require_int(row, "prev_repos", p)
        _require_num(row, "prev_pct", p)
        _require_int(row, "curr_repos", p)
        _require_num(row, "curr_pct", p)

    for idx, item in enumerate(_require_list(payload["top_packages"], "telemetry.top_packages")):
        p = f"telemetry.top_packages[{idx}]"
        row = _require_dict(item, p)
        _require_str(row, "ecosystem", p)
        _require_str(row, "package", p)
        _require_int(row, "repos_curr", p)

    for idx, item in enumerate(_require_list(payload["package_movers"], "telemetry.package_movers")):
        p = f"telemetry.package_movers[{idx}]"
        row = _require_dict(item, p)
        _require_str(row, "ecosystem", p)
        _require_str(row, "package", p)
        _require_int(row, "repos_prev", p)
        _require_int(row, "repos_curr", p)
        _require_int(row, "delta", p)

    migrations = _require_dict(payload["stack_migrations"], "telemetry.stack_migrations")
    for eco in ("python", "js", "rust", "go"):
        if eco not in migrations:
            raise ContractValidationError(f"telemetry.stack_migrations: missing ecosystem '{eco}'")
        _require_list(migrations[eco], f"telemetry.stack_migrations.{eco}")

    for idx, item in enumerate(_require_list(payload["dependency_bloat"], "telemetry.dependency_bloat")):
        p = f"telemetry.dependency_bloat[{idx}]"
        row = _require_dict(item, p)
        _require_int(row, "snap_year", p)
        _require_num(row, "median_pkgs", p)
        _require_num(row, "mean_pkgs", p)

    hyp_items = _require_list(payload["hypotheses"], "telemetry.hypotheses")
    expected_hyp_ids = ["H1", "H2", "H3", "H4", "H5", "H6"]
    if len(hyp_items) != len(expected_hyp_ids):
        raise ContractValidationError(
            f"telemetry.hypotheses must contain {len(expected_hyp_ids)} items (H1-H6), got {len(hyp_items)}"
        )
    actual_hyp_ids: list[str] = []
    for idx, item in enumerate(hyp_items):
        p = f"telemetry.hypotheses[{idx}]"
        row = _require_dict(item, p)
        _require_keys(
            row,
            (
                "id",
                "question",
                "answer",
                "verdict",
                "magnitude",
                "metric_name",
                "effect_size",
                "p_adj",
                "n_left",
                "n_right",
                "h0",
                "h1",
                "method",
            ),
            p,
        )
        actual_hyp_ids.append(_require_str(row, "id", p))
    if actual_hyp_ids != expected_hyp_ids:
        raise ContractValidationError(
            f"telemetry.hypotheses IDs mismatch: expected {expected_hyp_ids}, got {actual_hyp_ids}"
        )

    ai_t = _require_dict(payload["ai_telemetry"], "telemetry.ai_telemetry")
    _require_keys(
        ai_t,
        ("monthly_surge", "agents_share", "hygiene_by_tier", "by_language_era", "by_language_year"),
        "telemetry.ai_telemetry",
    )

    size = serialized_size_bytes(payload)
    if size > max_bytes:
        raise ContractValidationError(f"telemetry.json byte budget exceeded: {size} > {max_bytes}")
    return size


def validate_repo_payload(payload: JsonDict) -> int:
    """Validate a per-repo ``repos/<slug>.json`` payload against the contract."""
    validate_no_nan_or_inf(payload, "repo")
    _require_keys(
        payload,
        ("repo_id", "slug", "scrape_status", "metadata", "timeline", "fossils", "top_dependencies", "ai_summary"),
        "repo",
    )
    _require_str(payload, "repo_id", "repo")
    _require_str(payload, "slug", "repo")
    _require_str(payload, "scrape_status", "repo")
    _require_dict(payload["metadata"], "repo.metadata")

    for idx, item in enumerate(_require_list(payload["timeline"], "repo.timeline")):
        p = f"repo.timeline[{idx}]"
        row = _require_dict(item, p)
        _require_keys(
            row,
            (
                "snapshot_date",
                "source_lines",
                "test_lines",
                "total_lines",
                "mean_age_years",
                "commits_in_month",
                "unique_authors_in_month",
                "is_bulk_event_suspected",
                "strata",
                "ai_commits",
                "bot_commits",
            ),
            p,
        )
        _require_str(row, "snapshot_date", p)
        _require_int(row, "source_lines", p)
        _require_int(row, "test_lines", p)
        _require_int(row, "total_lines", p)
        _require_num(row, "mean_age_years", p)
        _require_int(row, "commits_in_month", p)
        _require_int(row, "unique_authors_in_month", p)
        _require_bool(row, "is_bulk_event_suspected", p)
        _require_int(row, "ai_commits", p)
        _require_int(row, "bot_commits", p)
        strata = _require_dict(row["strata"], f"{p}.strata")
        for yr, lines in strata.items():
            if not isinstance(yr, str) or not _is_int(lines):
                raise ContractValidationError(f"{p}.strata[{yr!r}]: expected str -> int")

    for idx, item in enumerate(_require_list(payload["fossils"], "repo.fossils")):
        p = f"repo.fossils[{idx}]"
        fossil = _require_dict(item, p)
        if "content" in fossil:
            raise ContractValidationError(f"{p}: forbidden 'content' field present in fossil")
        _require_keys(fossil, ("fossil_type", "year", "file_path", "file_category", "commit_sha", "line_number"), p)

    for idx, item in enumerate(_require_list(payload["top_dependencies"], "repo.top_dependencies")):
        p = f"repo.top_dependencies[{idx}]"
        dep = _require_dict(item, p)
        _require_keys(dep, ("ecosystem", "package", "version_spec", "dep_kind"), p)

    ai_sum = _require_dict(payload["ai_summary"], "repo.ai_summary")
    _require_keys(
        ai_sum,
        (
            "total_commits",
            "ai_commits",
            "ai_share_pct",
            "bot_share_pct",
            "conventional_pct",
            "burst_5m_pct",
            "top_agent",
        ),
        "repo.ai_summary",
    )
    _require_int(ai_sum, "total_commits", "repo.ai_summary")
    _require_int(ai_sum, "ai_commits", "repo.ai_summary")
    _require_num(ai_sum, "ai_share_pct", "repo.ai_summary")
    _require_num(ai_sum, "bot_share_pct", "repo.ai_summary")
    _require_num(ai_sum, "conventional_pct", "repo.ai_summary")
    _require_num(ai_sum, "burst_5m_pct", "repo.ai_summary")
    _require_str(ai_sum, "top_agent", "repo.ai_summary")

    return serialized_size_bytes(payload)

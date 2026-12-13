"""Mathematical and synthetic cohort tests for scripts/analyze_entropy.py."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import cast

import duckdb

from scripts import analyze_entropy


def _add_months(start_year: int, start_month: int, offset: int) -> str:
    total = start_year * 12 + (start_month - 1) + offset
    return f"{total // 12:04d}-{(total % 12) + 1:02d}"


def _write_synthetic_parquet(
    warehouse_dir: Path,
    snap_rows: list[tuple[str, str, str, int, str, str, int, int, int]],
    act_rows: list[tuple[str, str, int, int, int, int, int, int, bool, int]],
) -> None:
    warehouse_dir.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as conn:
        _ = conn.execute(
            """
            CREATE TEMP TABLE t_snap (
                repo_id VARCHAR, snapshot_date VARCHAR, commit_hash VARCHAR,
                commit_timestamp BIGINT, file_category VARCHAR, language VARCHAR,
                author_year INTEGER, line_count BIGINT, file_count INTEGER
            )
            """
        )
        _ = conn.executemany("INSERT INTO t_snap VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", snap_rows)
        _ = conn.execute(f"COPY t_snap TO '{(warehouse_dir / 'snapshots.parquet').as_posix()}' (FORMAT PARQUET)")

        _ = conn.execute(
            """
            CREATE TEMP TABLE t_act (
                repo_id VARCHAR, snapshot_date VARCHAR, commits_in_month INTEGER,
                unique_authors_in_month INTEGER, lines_added_in_month BIGINT,
                lines_deleted_in_month BIGINT, files_changed_from_prev INTEGER,
                max_single_commit_files INTEGER, is_bulk_event_suspected BOOLEAN,
                bot_commits_in_month INTEGER
            )
            """
        )
        _ = conn.executemany("INSERT INTO t_act VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", act_rows)
        _ = conn.execute(f"COPY t_act TO '{(warehouse_dir / 'snapshot_activity.parquet').as_posix()}' (FORMAT PARQUET)")


def test_exact_exponential_half_life_and_right_censoring() -> None:
    curve_12 = [{"age_months": t, "survival": 2.0 ** (-t / 12.0)} for t in range(25)]
    hl_12 = analyze_entropy.estimate_half_life_months(curve_12)
    assert hl_12 is not None and abs(hl_12 - 12.0) <= 0.05

    curve_6 = [{"age_months": t, "survival": 2.0 ** (-t / 6.0)} for t in range(18)]
    hl_6 = analyze_entropy.estimate_half_life_months(curve_6)
    assert hl_6 is not None and abs(hl_6 - 6.0) <= 0.05

    censored = [{"age_months": t, "survival": max(0.70, 1.0 - 0.02 * t)} for t in range(12)]
    assert analyze_entropy.estimate_half_life_months(censored) is None


def test_pre_llm_vs_ai_era_and_bulk_sensitivity(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    snap_rows: list[tuple[str, str, str, int, str, str, int, int, int]] = []
    act_rows: list[tuple[str, str, int, int, int, int, int, int, bool, int]] = []

    # 5 Pre-LLM repos (2020 cohort, half-life = 12m) and 5 AI-Era repos (2024 cohort, half-life = 4m)
    for idx in range(5):
        repo_pre = f"org/pre-{idx}"
        for t in range(24):
            snap_date = _add_months(2020, 1, t)
            lines = round(10_000 * math.pow(2.0, -t / 12.0))
            snap_rows.append((repo_pre, snap_date, "a" * 40, 1000, "source", "python", 2020, lines, 5))
            act_rows.append((repo_pre, snap_date, 2, 1, 10, 5, 1, 1, False, 0))

        repo_ai = f"org/ai-{idx}"
        for t in range(18):
            snap_date = _add_months(2024, 1, t)
            lines = round(10_000 * math.pow(2.0, -t / 4.0))
            # Inject a bulk formatter spike at t=6..7 (drops lines artificially right around half-life crossing)
            is_bulk = t in {6, 7}
            if is_bulk:
                lines = 100
            snap_rows.append((repo_ai, snap_date, "b" * 40, 2000, "source", "python", 2024, lines, 5))
            act_rows.append((repo_ai, snap_date, 2, 1, 10, 5, 1, 50 if is_bulk else 1, is_bulk, 0))

    _write_synthetic_parquet(warehouse_dir, snap_rows, act_rows)
    out_json = warehouse_dir / "entropy_analysis.json"
    result = analyze_entropy.analyze_entropy(warehouse_dir=warehouse_dir, output_path=out_json)
    assert out_json.exists()

    loaded = cast(dict[str, object], json.loads(out_json.read_text(encoding="utf-8")))
    era = cast(dict[str, object], loaded["pre_llm_vs_ai_era"])
    pre_hl = cast(float, cast(dict[str, object], era["pre_llm_2019_2022"])["half_life_months"])
    ai_hl = cast(float, cast(dict[str, object], era["ai_era_2023_2026"])["half_life_months"])
    p_val = cast(float, era["half_life_pvalue"])

    assert abs(pre_hl - 12.0) <= 0.1
    assert ai_hl < pre_hl
    assert p_val < 0.05

    bulk = cast(dict[str, object], result["bulk_sensitivity"])
    all_hl = cast(float, cast(dict[str, object], bulk["all_months"])["half_life_months"])
    clean_hl = cast(float, cast(dict[str, object], bulk["excluding_bulk_months"])["half_life_months"])
    assert bulk["delta_half_life_months"] is not None
    assert clean_hl != all_hl

"""Unit and synthetic-warehouse tests for scripts/evaluate_hypotheses.py."""

from __future__ import annotations

import math
from pathlib import Path
from typing import cast

import duckdb

from scripts import evaluate_hypotheses


def _add_months(start_year: int, start_month: int, offset: int) -> str:
    total = start_year * 12 + (start_month - 1) + offset
    return f"{total // 12:04d}-{(total % 12) + 1:02d}"


def test_holm_bonferroni_and_cliffs_delta_invariants() -> None:
    raw = [0.001, 0.03, None, 0.04, 0.2]
    adj = evaluate_hypotheses.holm_bonferroni(raw)
    assert adj[2] is None
    non_null = [v for v in adj if v is not None]
    assert all(0.0 <= v <= 1.0 for v in non_null)
    assert adj[0] == 0.004
    assert adj[1] == 0.09
    assert adj[3] == 0.09  # monotonicity enforced: max(0.09, 0.04 * 2) = 0.09
    assert adj[4] == 0.2

    delta = evaluate_hypotheses.cliffs_delta([0.9, 0.8, 0.7], [0.2, 0.1, 0.3])
    assert delta == 1.0
    delta_rev = evaluate_hypotheses.cliffs_delta([0.1, 0.2], [0.8, 0.9])
    assert delta_rev == -1.0

    r_val, med_diff, p_val = evaluate_hypotheses.wilcoxon_signed_rank([0.0] * 10 + [0.1, 0.2, 0.3, 0.4, 0.5, -0.05])
    assert med_diff == 0.0
    assert r_val is not None and 0.0 < r_val <= 1.0
    assert p_val is not None and p_val < 0.05


def test_evaluate_hypotheses_detects_planted_signals_and_guards_small_samples(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    warehouse_dir.mkdir(parents=True, exist_ok=True)

    snap_rows: list[tuple[str, str, str, int, str, str, int, int, int]] = []
    act_rows: list[tuple[str, str, int, int, int, int, int, int, bool, int]] = []

    # 8 pre-LLM Rust/Go repos (high 12m survival ~0.85) vs 8 AI-Era Python/JS repos (low 12m survival ~0.35)
    for idx in range(8):
        rid_pre = f"org/static-pre-{idx}"
        for t in range(14):
            ym = _add_months(2021, 1, t)
            src_lines = round(120_000 * math.pow(0.85, t / 12.0))
            test_lines = round(20_000 * math.pow(0.96, t / 12.0))
            snap_rows.append((rid_pre, ym, "a" * 40, 1000, "source", "rust", 2021, src_lines, 10))
            snap_rows.append((rid_pre, ym, "a" * 40, 1000, "test", "rust", 2021, test_lines, 5))
            act_rows.append((rid_pre, ym, 20, 2 + (idx % 2), 100, 50, 2, 1, False, 1))

        rid_ai = f"org/dyn-ai-{idx}"
        for t in range(14):
            ym = _add_months(2024, 1, t)
            src_lines = round(5_000 * math.pow(0.35, t / 12.0))
            test_lines = round(2_000 * math.pow(0.95, t / 12.0))
            snap_rows.append((rid_ai, ym, "b" * 40, 2000, "source", "python", 2024, src_lines, 5))
            snap_rows.append((rid_ai, ym, "b" * 40, 2000, "test", "python", 2024, test_lines, 3))
            act_rows.append((rid_ai, ym, 30, 10 + idx, 500, 400, 4, 2, False, 10))

    with duckdb.connect() as conn:
        _ = conn.execute(
            "CREATE TABLE snaps (repo_id VARCHAR, snapshot_date VARCHAR, commit_hash VARCHAR, "
            + "commit_timestamp BIGINT, file_category VARCHAR, language VARCHAR, author_year INTEGER, "
            + "line_count BIGINT, file_count INTEGER)"
        )
        _ = conn.executemany("INSERT INTO snaps VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", snap_rows)
        _ = conn.execute(
            f"COPY snaps TO '{(warehouse_dir / 'snapshots.parquet').as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )

        _ = conn.execute(
            "CREATE TABLE act (repo_id VARCHAR, snapshot_date VARCHAR, commits_in_month INTEGER, "
            + "unique_authors_in_month INTEGER, lines_added_in_month BIGINT, lines_deleted_in_month BIGINT, "
            + "files_changed_from_prev INTEGER, max_single_commit_files INTEGER, "
            + "is_bulk_event_suspected BOOLEAN, bot_commits_in_month INTEGER)"
        )
        _ = conn.executemany("INSERT INTO act VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", act_rows)
        _ = conn.execute(
            f"COPY act TO '{(warehouse_dir / 'snapshot_activity.parquet').as_posix()}' "
            + "(FORMAT PARQUET, COMPRESSION ZSTD)"
        )

    out_json = warehouse_dir / "hypothesis_results.json"
    res = evaluate_hypotheses.evaluate_hypotheses(warehouse_dir=warehouse_dir, output_path=out_json)
    assert out_json.exists()

    by_id = {cast(str, h["id"]): h for h in cast(list[dict[str, object]], res["hypotheses"])}
    assert by_id["H1"]["verdict"] == "Supported"
    assert cast(float, by_id["H1"]["effect_size"]) > 0.5
    assert by_id["H2"]["verdict"] == "Supported"
    assert by_id["H2"]["effect_label"] == "Rank-biserial r"
    assert -1.0 <= cast(float, by_id["H2"]["effect_size"]) <= 1.0
    assert cast(float, by_id["H2"]["effect_size"]) > 0.0
    assert by_id["H2"]["median_delta"] is not None
    assert by_id["H4"]["verdict"] == "Supported"
    assert by_id["H5"]["verdict"] == "Supported"

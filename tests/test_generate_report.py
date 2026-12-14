"""End-to-end synthetic warehouse tests for scripts/generate_report.py."""

from __future__ import annotations

import json
import math
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import cast

import duckdb

from scripts import analyze_entropy, generate_report


def _add_months(start_year: int, start_month: int, offset: int) -> str:
    total = start_year * 12 + (start_month - 1) + offset
    return f"{total // 12:04d}-{(total % 12) + 1:02d}"


def build_synthetic_warehouse(warehouse_dir: Path) -> None:
    warehouse_dir.mkdir(parents=True, exist_ok=True)
    snap_rows: list[tuple[str, str, str, int, str, str, int, int, int]] = []
    act_rows: list[tuple[str, str, int, int, int, int, int, int, bool, int]] = []
    meta_rows: list[tuple[str, str, str, str, int, str]] = []

    for idx in range(4):
        repo_pre = f"org/pre-{idx}"
        meta_rows.append((repo_pre, "Python", "2019_2022", "MIT", 5000 + idx, f"https://github.com/{repo_pre}"))
        for t in range(20):
            snap_date = _add_months(2020, 1, t)
            lines = round(10_000 * math.pow(2.0, -t / 12.0))
            snap_rows.append((repo_pre, snap_date, "a" * 40, 1000, "source", "python", 2020, lines, 5))
            act_rows.append((repo_pre, snap_date, 10, 3, 200, 100, 2, 2, False, 1))

        repo_ai = f"org/ai-{idx}"
        meta_rows.append((repo_ai, "Rust", "2023_2026", "Apache-2.0", 3000 + idx, f"https://github.com/{repo_ai}"))
        for t in range(14):
            snap_date = _add_months(2024, 1, t)
            lines = round(10_000 * math.pow(2.0, -t / 4.0))
            snap_rows.append((repo_ai, snap_date, "b" * 40, 2000, "source", "rust", 2024, lines, 5))
            act_rows.append((repo_ai, snap_date, 25, 6, 800, 300, 4, 3, False, 2))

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

        _ = conn.execute(
            "CREATE TABLE meta (repo_id VARCHAR, primary_language VARCHAR, era_cohort VARCHAR, "
            + "spdx_id VARCHAR, stargazer_count INTEGER, url VARCHAR)"
        )
        _ = conn.executemany("INSERT INTO meta VALUES (?, ?, ?, ?, ?, ?)", meta_rows)
        _ = conn.execute(
            f"COPY meta TO '{(warehouse_dir / 'repos_metadata.parquet').as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )

    with sqlite3.connect(warehouse_dir / "runs.db") as sconn:
        _ = sconn.execute(
            "CREATE TABLE repo_runs (repo_id TEXT PRIMARY KEY, status TEXT, duration_sec REAL, "
            + "error_msg TEXT, last_snapshot TEXT, updated_at TEXT)"
        )
        for idx in range(4):
            _ = sconn.execute(
                "INSERT INTO repo_runs VALUES (?, 'completed', 10.0, NULL, '2021-08', '2026-01-01')",
                (f"org/pre-{idx}",),
            )
            status = "completed" if idx < 3 else "failed"
            _ = sconn.execute(
                "INSERT INTO repo_runs VALUES (?, ?, 20.0, NULL, '2025-02', '2026-01-01')",
                (f"org/ai-{idx}", status),
            )


def test_generate_report_all_sections_parity_and_valid_svgs(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    build_synthetic_warehouse(warehouse_dir)
    entropy = analyze_entropy.analyze_entropy(warehouse_dir=warehouse_dir)

    report_path, svg_paths = generate_report.generate_report(
        warehouse_dir=warehouse_dir,
        quarter="2026_Q4",
    )
    assert report_path.exists()
    text = report_path.read_text(encoding="utf-8")

    for section in range(1, 7):
        assert f"## {section}." in text
    assert "7 completed, 1 partial" in text

    overall = cast(dict[str, object], entropy["overall_source"])
    hl = cast(float, overall["half_life_months"])
    assert f"{hl:.2f} months" in text

    assert len(svg_paths) == 3
    for svg in svg_paths:
        assert svg.exists()
        assert svg.with_suffix(".png").exists()
        root = ET.fromstring(svg.read_text(encoding="utf-8"))
        assert root.tag.endswith("svg")
    assert "AI-Era" in svg_paths[0].read_text(encoding="utf-8")
    assert "Python" in svg_paths[1].read_text(encoding="utf-8")
    assert "source" in svg_paths[2].read_text(encoding="utf-8")


def test_generate_report_quarterly_qoq_mode_and_3m_window(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    build_synthetic_warehouse(warehouse_dir)

    # Inject a huge non-bulk spike in an old month (2020-01) so baseline includes it
    # while quarterly mode (--prev-analysis, 3-month window) excludes it.
    act_path = warehouse_dir / "snapshot_activity.parquet"
    with duckdb.connect() as conn:
        _ = conn.execute(
            f"CREATE TABLE act_tmp AS SELECT * FROM '{act_path.as_posix()}';"
            + "INSERT INTO act_tmp VALUES ('org/old-spike', '2020-01', 50, 10, 9999999, 1000, 5, 2, FALSE, 0);"
            + f"COPY act_tmp TO '{act_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);"
        )

    entropy = analyze_entropy.analyze_entropy(warehouse_dir=warehouse_dir)
    era = cast(dict[str, object], entropy["pre_llm_vs_ai_era"])
    ai_cur = cast(dict[str, object], era["ai_era_2023_2026"])
    pre_cur = cast(dict[str, object], era["pre_llm_2019_2022"])
    ai_med = cast(float, ai_cur["median_repo_half_life_months"])
    pre_med = cast(float, pre_cur["median_repo_half_life_months"])

    prev_path = tmp_path / "prev_entropy.json"
    _ = prev_path.write_text(
        json.dumps(
            {
                "overall_source": {"half_life_months": 10.0, "median_repo_half_life_months": 8.0},
                "pre_llm_vs_ai_era": {
                    "pre_llm_2019_2022": {"median_repo_half_life_months": pre_med - 1.5},
                    "ai_era_2023_2026": {"median_repo_half_life_months": ai_med + 0.5},
                },
            }
        ),
        encoding="utf-8",
    )

    qoq_report, _ = generate_report.generate_report(
        warehouse_dir=warehouse_dir,
        output_dir=warehouse_dir / "qoq_reports",
        quarter="2027_Q1",
        prev_analysis_path=prev_path,
    )
    qoq_text = qoq_report.read_text(encoding="utf-8")
    assert "vs. Prior" in qoq_text
    assert "+1.50 mo" in qoq_text
    assert "-0.50 mo" in qoq_text
    assert "latest 3-month quarter window" in qoq_text
    assert "org/old-spike" not in qoq_text

"""Equal-horizon and poisoned-December exclusion tests for scripts/generate_annual_report.py."""

from __future__ import annotations

import re
from pathlib import Path

import duckdb

from scripts import generate_annual_report


def _add_months(start_year: int, start_month: int, offset: int) -> str:
    total = start_year * 12 + (start_month - 1) + offset
    return f"{total // 12:04d}-{(total % 12) + 1:02d}"


def test_compute_horizon_windows_equal_12_months() -> None:
    sample_a, sample_b = generate_annual_report.compute_horizon_windows(2026)
    assert sample_a == ("2024-12", "2025-11")
    assert sample_b == ("2025-12", "2026-11")


def test_generate_theseus_wrapped_excludes_partial_december_and_renders_svgs(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    warehouse_dir.mkdir(parents=True, exist_ok=True)

    snap_rows: list[tuple[str, str, str, int, str, str, int, int, int]] = []
    act_rows: list[tuple[str, str, int, int, int, int, int, int, bool, int]] = []
    dep_rows: list[tuple[str, str, str, str, str, str, str, str]] = []

    for offset in range(25):  # 2024-12 through 2026-12 (month 24 is partial 2026-12!)
        ym = _add_months(2024, 12, offset)
        if ym == "2026-12":
            # Poisoned partial-December rows that MUST be ignored
            snap_rows.append(("org/poison-december", ym, "z" * 40, 9999, "source", "haskell", 2026, 9_000_000, 100))
            act_rows.append(("org/poison-december", ym, 100, 10, 9_999_999, 1000, 5, 2, False, 100))
            dep_rows.append(
                ("org/poison-december", ym, "z" * 40, "pypi", "pyproject.toml", "poison-pkg", "1.0", "runtime")
            )
            continue

        # Small repo (Python growing) + Large repo (PHP shrinking)
        py_lines = 5_000 + offset * 200
        snap_rows.append(("org/small-py", ym, "a" * 40, 1000, "source", "python", 2024, py_lines, 5))
        act_rows.append(("org/small-py", ym, 20, 4, 400, 100, 2, 1, False, 2))
        dep_rows.append(("org/small-py", ym, "a" * 40, "pypi", "pyproject.toml", "ruff", ">=0.5", "dev"))

        php_lines = max(20_000, 200_000 - offset * 5_000)
        snap_rows.append(("org/large-php", ym, "b" * 40, 2000, "source", "php", 2023, php_lines, 20))
        act_rows.append(("org/large-php", ym, 40, 8, 1000, 6000, 5, 3, False, 4))
        dep_rows.append(("org/large-php", ym, "b" * 40, "npm", "package.json", "vite", "^5.0", "dev"))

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
            "CREATE TABLE deps (repo_id VARCHAR, snapshot_date VARCHAR, commit_hash VARCHAR, "
            + "ecosystem VARCHAR, manifest_path VARCHAR, package VARCHAR, version_spec VARCHAR, dep_kind VARCHAR)"
        )
        _ = conn.executemany("INSERT INTO deps VALUES (?, ?, ?, ?, ?, ?, ?, ?)", dep_rows)
        _ = conn.execute(
            f"COPY deps TO '{(warehouse_dir / 'dependencies.parquet').as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )

    report_path, pngs = generate_annual_report.generate_annual_report(
        warehouse_dir=warehouse_dir,
        year=2026,
        asset_prefix="../assets/notes_assets/wrapped-2026",
    )
    assert report_path.exists()
    text = report_path.read_text(encoding="utf-8")

    assert text.startswith("---\nlayout: post\n")
    assert 'title: "The Theseus Index: 2026 Wrapped (Annual Year-over-Year Analysis)"' in text
    assert "<svg xmlns=" in text
    assert "ANNUAL WRAPPED · 2026" in text
    assert "The Theseus Index: 2026 Wrapped" in text
    assert "author: Asif Sayyed\n" in text
    assert "  - yearly\n  - theseus\n" in text
    assert "<style>\n.post-header h1 {" in text
    for heading in (
        "## Abstract",
        "## 1. Introduction",
        "### 1.1 Metric and Size-Tier Definitions",
        "## 2. Methodology: Equal-Horizon Matched Cohort Design",
        "## 3. Empirical Findings",
        "### 3.7 Confirmatory Hypotheses (H1-H6)",
        "## 4. Discussion and Threats to Validity",
        "## 5. Conclusion and Reproducibility",
        "### 5.1 Reproduction Steps",
        "## References",
    ):
        assert heading in text
    assert "**H1**" in text
    assert "scripts/evaluate_hypotheses.py" in text

    sidenote_ids = re.findall(r'\{%\s*sidenote\s+"([a-z0-9-]+)"\s*%\}', text)
    assert len(sidenote_ids) >= 3
    assert len(sidenote_ids) == len(set(sidenote_ids))
    assert len(sidenote_ids) == len(re.findall(r"\{%\s*endsidenote\s*%\}", text))

    assert "org/poison-december" not in text
    assert "Haskell" not in text
    assert "poison-pkg" not in text
    assert "`Python`" in text
    assert "`PHP`" in text
    assert "Small (<10k lines)" in text
    assert "Large (100k-1M)" in text

    assert len(pngs) == 6
    assert "../assets/notes_assets/wrapped-2026/wrapped_stack_migrations.png" in text
    assert "../assets/notes_assets/wrapped-2026/wrapped_dependency_bloat.png" in text
    assert ".svg" not in text
    for png in pngs:
        assert png.exists()
        assert not png.with_suffix(".svg").exists()
        assert png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

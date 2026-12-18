"""Deterministic export and safety tests for scripts/export_observatory_json.py."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import duckdb

from scripts import export_observatory_json
from tests.test_generate_quarterly_report import build_synthetic_warehouse


def test_export_observatory_json_deterministic_and_safe(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    build_synthetic_warehouse(warehouse_dir)

    # Add fossils_metadata.parquet and verify zero `content` leaks
    with duckdb.connect() as conn:
        _ = conn.execute(
            "CREATE TABLE fossils (repo_id VARCHAR, fossil_type VARCHAR, timestamp BIGINT, "
            + "year VARCHAR, file_path VARCHAR, file_category VARCHAR, commit_sha VARCHAR, "
            + "view_commit VARCHAR, line_number INTEGER)"
        )
        _ = conn.execute(
            "INSERT INTO fossils VALUES ('org/pre-0', 'survivor', 1600000000, '2020', "
            + "'src/app.py', 'source', 'abc1234', 'abc1234', 10)"
        )
        _ = conn.execute(
            f"COPY fossils TO '{(warehouse_dir / 'fossils_metadata.parquet').as_posix()}' "
            + "(FORMAT PARQUET, COMPRESSION ZSTD)"
        )

    out_a = tmp_path / "out_a"
    out_b = tmp_path / "out_b"

    idx_a, repos_a = export_observatory_json.export_observatory_json(
        warehouse_dir=warehouse_dir,
        out_dir=out_a,
        quarter="2026_Q4",
    )
    idx_b, _ = export_observatory_json.export_observatory_json(
        warehouse_dir=warehouse_dir,
        out_dir=out_b,
        quarter="2026_Q4",
    )

    assert idx_a.read_bytes() == idx_b.read_bytes()
    assert len(repos_a) == 8

    index_data = cast(dict[str, object], json.loads(idx_a.read_text(encoding="utf-8")))
    summary = cast(dict[str, int], index_data["corpus_summary"])
    assert summary == {"total_repos": 8, "completed_repos": 7, "partial_repos": 1}

    sample_repo = cast(dict[str, object], json.loads((out_a / "repos" / "org__pre-0.json").read_text(encoding="utf-8")))
    assert sample_repo["scrape_status"] == "completed"
    fossils = cast(list[dict[str, object]], sample_repo["fossils"])
    assert len(fossils) == 1
    assert "content" not in fossils[0]

    partial_repo = cast(dict[str, object], json.loads((out_a / "repos" / "org__ai-3.json").read_text(encoding="utf-8")))
    assert partial_repo["scrape_status"] == "partial"
    assert "qoq_deltas" not in index_data

    prev_path = tmp_path / "prev_entropy.json"
    _ = prev_path.write_text(
        json.dumps(
            {
                "overall_source": {"half_life_months": 10.0, "median_repo_half_life_months": 8.0},
                "pre_llm_vs_ai_era": {
                    "pre_llm_2019_2022": {"median_repo_half_life_months": 10.0},
                    "ai_era_2023_2026": {"median_repo_half_life_months": 5.0},
                },
            }
        ),
        encoding="utf-8",
    )
    out_qoq = tmp_path / "out_qoq"
    idx_qoq, _ = export_observatory_json.export_observatory_json(
        warehouse_dir=warehouse_dir,
        out_dir=out_qoq,
        quarter="2027_Q1",
        prev_analysis_path=prev_path,
    )
    qoq_data = cast(dict[str, object], json.loads(idx_qoq.read_text(encoding="utf-8")))
    assert "qoq_deltas" in qoq_data
    deltas = cast(dict[str, object], qoq_data["qoq_deltas"])
    assert "ai_era_median_half_life_delta_mo" in deltas

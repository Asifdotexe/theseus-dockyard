"""Deterministic export, contract validation, and parity tests for scripts/export_observatory_json.py."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import cast

import duckdb
import pytest

from scripts import export_observatory_json, observatory_contract, warehouse_telemetry
from tests.test_generate_quarterly_report import build_synthetic_warehouse


def _add_synthetic_ai_and_hypotheses(warehouse_dir: Path) -> None:
    with duckdb.connect() as conn:
        _ = conn.execute(
            "CREATE TABLE ai_commits ("
            "repo_id VARCHAR, snapshot_date VARCHAR, total_commits INTEGER, "
            "ai_commits_in_month INTEGER, ai_coauthored_commits INTEGER, ai_bot_commits INTEGER, "
            "ai_agent_json VARCHAR, conventional_commits_in_month INTEGER, "
            "weekend_commits_in_month INTEGER, burst_commits_in_month INTEGER, "
            "revert_commits_in_month INTEGER, avg_commit_msg_chars DOUBLE)"
        )
        _ = conn.execute(
            "INSERT INTO ai_commits VALUES "
            "('org/pre-0', '2026-06', 20, 4, 3, 1, '{\"claude\": 3, \"copilot\": 1}', 10, 2, 1, 0, 52.0),"
            "('org/ai-0', '2026-06', 10, 5, 4, 1, '{\"cursor\": 5}', 6, 1, 2, 1, 48.0)"
        )
        _ = conn.execute(
            f"COPY ai_commits TO '{(warehouse_dir / 'ai_commits.parquet').as_posix()}' "
            "(FORMAT PARQUET, COMPRESSION ZSTD)"
        )

    _ = (warehouse_dir / "hypothesis_results.json").write_text(
        json.dumps(
            {
                "hypotheses": [
                    {
                        "id": f"H{idx}",
                        "question": f"Synthetic hypothesis H{idx}?",
                        "null_hypothesis": "No difference between cohorts.",
                        "test": "Mann-Whitney U",
                        "group_a": "Pre-LLM",
                        "group_b": "AI-Era",
                        "n_a": 100,
                        "n_b": 120,
                        "effect_label": "Cliff's delta",
                        "effect_size": -0.125,
                        "p_adj": 0.001,
                        "verdict": "Supported",
                    }
                    for idx in range(1, 7)
                ]
            }
        ),
        encoding="utf-8",
    )


def test_export_observatory_json_deterministic_and_safe(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    build_synthetic_warehouse(warehouse_dir)
    _add_synthetic_ai_and_hypotheses(warehouse_dir)

    with duckdb.connect() as conn:
        _ = conn.execute(
            "CREATE TABLE fossils (repo_id VARCHAR, fossil_type VARCHAR, timestamp BIGINT, "
            "year VARCHAR, file_path VARCHAR, file_category VARCHAR, commit_sha VARCHAR, "
            "view_commit VARCHAR, line_number INTEGER)"
        )
        _ = conn.execute(
            "INSERT INTO fossils VALUES ('org/pre-0', 'survivor', 1600000000, '2020', "
            "'src/app.py', 'source', 'abc1234', 'abc1234', 10)"
        )
        _ = conn.execute(
            f"COPY fossils TO '{(warehouse_dir / 'fossils_metadata.parquet').as_posix()}' "
            "(FORMAT PARQUET, COMPRESSION ZSTD)"
        )

    out_a = tmp_path / "out_a"
    out_b = tmp_path / "out_b"
    timings: dict[str, float] = {}

    idx_a, repos_a = export_observatory_json.export_observatory_json(
        warehouse_dir=warehouse_dir,
        out_dir=out_a,
        quarter="2026_Q4",
        timings_out=timings,
    )
    idx_b, repos_b = export_observatory_json.export_observatory_json(
        warehouse_dir=warehouse_dir,
        out_dir=out_b,
        quarter="2026_Q4",
    )

    assert idx_a.read_bytes() == idx_b.read_bytes()
    assert (out_a / "telemetry.json").read_bytes() == (out_b / "telemetry.json").read_bytes()
    assert len(repos_a) == 8
    for p_a, p_b in zip(sorted(repos_a), sorted(repos_b), strict=True):
        assert p_a.read_bytes() == p_b.read_bytes()

    assert set(timings) == {"duckdb_ms", "telemetry_ms", "validate_ms", "serialize_ms", "io_ms"}

    index_data = cast(dict[str, object], json.loads(idx_a.read_text(encoding="utf-8")))
    _ = observatory_contract.validate_index_payload(index_data)
    summary = cast(dict[str, int], index_data["corpus_summary"])
    assert summary == {"total_repos": 8, "completed_repos": 7, "partial_repos": 1}

    repos_rows = cast(list[dict[str, object]], index_data["repos"])
    pre0_row = next(r for r in repos_rows if r["repo_id"] == "org/pre-0")
    assert pre0_row["latest_ai_share"] == 20.0
    assert isinstance(pre0_row["latest_bot_share"], float)

    telemetry_data = cast(dict[str, object], json.loads((out_a / "telemetry.json").read_text(encoding="utf-8")))
    _ = observatory_contract.validate_telemetry_payload(telemetry_data)

    sample_repo = cast(dict[str, object], json.loads((out_a / "repos" / "org__pre-0.json").read_text(encoding="utf-8")))
    _ = observatory_contract.validate_repo_payload(sample_repo)
    assert sample_repo["scrape_status"] == "completed"
    fossils = cast(list[dict[str, object]], sample_repo["fossils"])
    assert len(fossils) == 1
    assert "content" not in fossils[0]

    timeline = cast(list[dict[str, object]], sample_repo["timeline"])
    assert timeline
    assert isinstance(timeline[0]["strata"], dict)
    assert sum(cast(dict[str, int], timeline[0]["strata"]).values()) == timeline[0]["total_lines"]
    ai_summary = cast(dict[str, object], sample_repo["ai_summary"])
    assert ai_summary["top_agent"] == "Claude"
    assert ai_summary["ai_commits"] == 4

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


def test_telemetry_numeric_parity(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    build_synthetic_warehouse(warehouse_dir)
    _add_synthetic_ai_and_hypotheses(warehouse_dir)

    out_dir = tmp_path / "out"
    _ = export_observatory_json.export_observatory_json(
        warehouse_dir=warehouse_dir,
        out_dir=out_dir,
        quarter="2026_Q4",
        year=2026,
    )
    telemetry = cast(dict[str, object], json.loads((out_dir / "telemetry.json").read_text(encoding="utf-8")))
    wrapped = warehouse_telemetry.fetch_wrapped_metrics(warehouse_dir, 2026)
    ai_raw = warehouse_telemetry.fetch_ai_commit_metrics(warehouse_dir, 2026)
    assert ai_raw is not None

    window = cast(dict[str, object], telemetry["window"])
    assert window["matched_repos"] == wrapped["matched_repo_count"]
    assert window["prev_label"] == "2025"
    assert window["curr_label"] == "2026"

    hyps = cast(list[dict[str, object]], telemetry["hypotheses"])
    assert len(hyps) == 6
    assert hyps[0]["id"] == "H1"
    assert hyps[0]["verdict"] == "Supported"
    assert hyps[0]["effect_size"] == -0.125
    assert hyps[0]["n_left"] == 100
    assert hyps[0]["n_right"] == 120

    ai_t = cast(dict[str, object], telemetry["ai_telemetry"])
    agents_t = cast(list[dict[str, object]], ai_t["agents_share"])
    agents_raw = cast(list[dict[str, object]], ai_raw["agents"])
    assert len(agents_t) == len(agents_raw)
    assert agents_t[0]["commits"] == agents_raw[0]["commits"]


def test_contract_rejects_nan_content_and_oversize(tmp_path: Path) -> None:
    with pytest.raises(observatory_contract.ContractValidationError, match="non-finite"):
        observatory_contract.validate_no_nan_or_inf({"x": math.nan})

    warehouse_dir = tmp_path / "warehouse"
    build_synthetic_warehouse(warehouse_dir)
    out_dir = tmp_path / "out"
    idx_path, repo_paths = export_observatory_json.export_observatory_json(
        warehouse_dir=warehouse_dir,
        out_dir=out_dir,
        quarter="2026_Q4",
    )
    index_data = cast(dict[str, object], json.loads(idx_path.read_text(encoding="utf-8")))
    with pytest.raises(observatory_contract.ContractValidationError, match="byte budget exceeded"):
        _ = observatory_contract.validate_index_payload(index_data, max_bytes=10)

    repo_data = cast(dict[str, object], json.loads(repo_paths[0].read_text(encoding="utf-8")))
    fossils = cast(list[dict[str, object]], repo_data["fossils"])
    fossils.append(
        {
            "fossil_type": "survivor",
            "year": "2020",
            "file_path": "a.py",
            "file_category": "source",
            "commit_sha": "abc",
            "line_number": 1,
            "content": "SECRET",
        }
    )
    with pytest.raises(observatory_contract.ContractValidationError, match="forbidden 'content'"):
        _ = observatory_contract.validate_repo_payload(repo_data)

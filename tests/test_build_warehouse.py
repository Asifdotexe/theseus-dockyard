"""Unit and schema/leakage tests for scripts/build_warehouse.py."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import duckdb
import pytest

from scripts import build_warehouse


def _write_repo_raw_files(
    raw_dir: Path,
    slug: str,
    *,
    include_deps: bool = True,
    fossil_content: str = "fn secret_code() {}",
) -> None:
    snap = {
        "snapshot_date": "2025-01",
        "commit_hash": "a" * 40,
        "commit_timestamp": 1736899200,
        "buckets": [
            {
                "file_category": "source",
                "language": "rust",
                "author_year": 2025,
                "line_count": 42,
                "file_count": 2,
            }
        ],
    }
    _ = (raw_dir / f"{slug}_history.jsonl").write_text(json.dumps(snap) + "\n", encoding="utf-8")

    activity = {
        "snapshot_date": "2025-01",
        "commits_in_month": 3,
        "unique_authors_in_month": 2,
        "lines_added_in_month": 50,
        "lines_deleted_in_month": 10,
        "files_changed_from_prev": 2,
        "max_single_commit_files": 2,
        "is_bulk_event_suspected": False,
        "bot_commits_in_month": 1,
    }
    _ = (raw_dir / f"{slug}_activity.jsonl").write_text(json.dumps(activity) + "\n", encoding="utf-8")

    if include_deps:
        dep = {
            "snapshot_date": "2025-01",
            "commit_hash": "a" * 40,
            "ecosystem": "pypi",
            "manifest_path": "pyproject.toml",
            "package": "polars",
            "version_spec": ">=1.0",
            "dep_kind": "runtime",
        }
        _ = (raw_dir / f"{slug}_deps.jsonl").write_text(json.dumps(dep) + "\n", encoding="utf-8")
    else:
        _ = (raw_dir / f"{slug}_deps.jsonl").write_text("", encoding="utf-8")

    fossils = {
        "genesis": {
            "timestamp": 1736899200,
            "file": "src/main.rs",
            "file_category": "source",
            "content": fossil_content,
            "year": "2025",
            "commit": "aaaaaaa",
            "view_commit": "a" * 40,
            "line": 1,
        },
        "survivor": {
            "timestamp": 1736899200,
            "file": "src/main.rs",
            "file_category": "source",
            "content": fossil_content,
            "year": "2025",
            "commit": "aaaaaaa",
            "view_commit": "a" * 40,
            "line": 1,
        },
    }
    _ = (raw_dir / f"{slug}_fossils.json").write_text(json.dumps(fossils), encoding="utf-8")


def test_build_warehouse_metrics_only_and_zero_leakage(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    raw_dir = warehouse_dir / "raw"
    raw_dir.mkdir(parents=True)

    manifest = {
        "repos": [
            {"repo_id": "org/mit-repo", "spdx_id": "MIT"},
            {"repo_id": "org/gpl-repo", "spdx_id": "GPL-3.0"},
            {"repo_id": "org/unknown-repo", "spdx_id": "NOASSERTION"},
        ]
    }
    manifest_path = warehouse_dir / "corpus_manifest.json"
    _ = manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    _write_repo_raw_files(raw_dir, "org__mit-repo", include_deps=True, fossil_content="fn mit_ok() {}")
    # Deliberately inject raw content into GPL and NOASSERTION fossil files
    _write_repo_raw_files(raw_dir, "org__gpl-repo", include_deps=False, fossil_content="fn gpl_secret() {}")
    _write_repo_raw_files(raw_dir, "org__unknown-repo", include_deps=True, fossil_content="fn noassert_secret() {}")

    counts = build_warehouse.build_warehouse(
        output_dir=warehouse_dir,
        raw_dir=raw_dir,
        manifest_path=manifest_path,
        export_permissive=False,
    )
    assert counts == {
        "snapshots.parquet": 3,
        "snapshot_activity.parquet": 3,
        "dependencies.parquet": 2,
        "fossils_metadata.parquet": 6,
    }
    assert not (warehouse_dir / "fossils_permissive.parquet").exists()

    with duckdb.connect() as conn:
        for table_name in counts:
            cols = {
                cast(str, row[0])
                for row in conn.execute(
                    f"DESCRIBE SELECT * FROM '{(warehouse_dir / table_name).as_posix()}'"
                ).fetchall()
            }
            assert "content" not in cols


def test_export_permissive_filters_strictly_to_allowlist(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    raw_dir = warehouse_dir / "raw"
    raw_dir.mkdir(parents=True)

    manifest = {
        "repos": [
            {"repo_id": "org/mit-repo", "spdx_id": "MIT"},
            {"repo_id": "org/gpl-repo", "spdx_id": "GPL-3.0"},
            {"repo_id": "org/unknown-repo", "spdx_id": "NOASSERTION"},
        ]
    }
    manifest_path = warehouse_dir / "corpus_manifest.json"
    _ = manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    _write_repo_raw_files(raw_dir, "org__mit-repo", fossil_content="x" * 250)
    _write_repo_raw_files(raw_dir, "org__gpl-repo", fossil_content="fn gpl_secret() {}")
    _write_repo_raw_files(raw_dir, "org__unknown-repo", fossil_content="fn unknown_secret() {}")

    _ = build_warehouse.build_warehouse(
        output_dir=warehouse_dir,
        raw_dir=raw_dir,
        manifest_path=manifest_path,
        export_permissive=True,
    )

    perm_path = warehouse_dir / "fossils_permissive.parquet"
    assert perm_path.exists()
    with duckdb.connect() as conn:
        rows = cast(
            list[tuple[str, str, str]],
            conn.execute(f"SELECT repo_id, spdx_id, content FROM '{perm_path.as_posix()}'").fetchall(),
        )
    assert len(rows) == 2
    assert all(
        repo_id == "org/mit-repo" and spdx_id == "MIT" and len(content) == 200 for repo_id, spdx_id, content in rows
    )


def test_validate_warehouse_catches_negative_line_count(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    raw_dir = warehouse_dir / "raw"
    raw_dir.mkdir(parents=True)
    _ = build_warehouse.build_warehouse(output_dir=warehouse_dir, raw_dir=raw_dir)

    snap_path = warehouse_dir / "snapshots.parquet"
    with duckdb.connect() as conn:
        _ = conn.execute(
            f"""
            COPY (
                SELECT
                    'org/bad'::VARCHAR AS repo_id,
                    '2025-01'::VARCHAR AS snapshot_date,
                    '{"a" * 40}'::VARCHAR AS commit_hash,
                    1736899200::BIGINT AS commit_timestamp,
                    'source'::VARCHAR AS file_category,
                    'rust'::VARCHAR AS language,
                    2025::INTEGER AS author_year,
                    -1::BIGINT AS line_count,
                    1::INTEGER AS file_count
            ) TO '{snap_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )

    with pytest.raises(AssertionError):
        _ = build_warehouse.validate_warehouse(warehouse_dir)

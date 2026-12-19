"""Pre-publish gate, packaging, and Zenodo/Hugging Face tests for scripts/publish_dataset.py."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import duckdb
import pytest

from scripts import publish_dataset
from tests.test_generate_quarterly_report import build_synthetic_warehouse


def _add_remaining_required_tables(warehouse_dir: Path) -> None:
    with duckdb.connect() as conn:
        _ = conn.execute(
            "CREATE TABLE deps (repo_id VARCHAR, snapshot_date VARCHAR, commit_hash VARCHAR, "
            + "ecosystem VARCHAR, manifest_path VARCHAR, package VARCHAR, version_spec VARCHAR, dep_kind VARCHAR)"
        )
        _ = conn.execute(
            "INSERT INTO deps VALUES ('org/pre-0', '2021-01', 'abc', 'pypi', 'pyproject.toml', "
            + "'duckdb', '>=1.0', 'runtime')"
        )
        _ = conn.execute(
            f"COPY deps TO '{(warehouse_dir / 'dependencies.parquet').as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )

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


def test_validate_warehouse_rejects_null_repo_id_and_fossil_content(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    build_synthetic_warehouse(warehouse_dir)
    _add_remaining_required_tables(warehouse_dir)

    # Inject a leaked `content` column into fossils_metadata.parquet
    fossils_path = warehouse_dir / "fossils_metadata.parquet"
    with duckdb.connect() as conn:
        _ = conn.execute("CREATE TABLE bad_fossils (repo_id VARCHAR, content VARCHAR)")
        _ = conn.execute("INSERT INTO bad_fossils VALUES ('org/pre-0', 'secret snippet')")
        _ = conn.execute(f"COPY bad_fossils TO '{fossils_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")

    with pytest.raises(ValueError, match="must not contain a 'content' column"):
        _ = publish_dataset.validate_warehouse(warehouse_dir)

    # Restore clean fossils_metadata, then inject null repo_id into dependencies.parquet
    _add_remaining_required_tables(warehouse_dir)
    deps_path = warehouse_dir / "dependencies.parquet"
    with duckdb.connect() as conn:
        _ = conn.execute("CREATE TABLE bad_deps (repo_id VARCHAR)")
        _ = conn.execute("INSERT INTO bad_deps VALUES (NULL)")
        _ = conn.execute(f"COPY bad_deps TO '{deps_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)")

    with pytest.raises(ValueError, match="null/empty repo_id"):
        _ = publish_dataset.validate_warehouse(warehouse_dir)


def test_validate_warehouse_rejects_non_permissive_fossils(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    build_synthetic_warehouse(warehouse_dir)
    _add_remaining_required_tables(warehouse_dir)

    with duckdb.connect() as conn:
        _ = conn.execute("CREATE TABLE perm (repo_id VARCHAR, content VARCHAR)")
        _ = conn.execute("INSERT INTO perm VALUES ('org/gpl-repo', 'gpl code')")
        _ = conn.execute(
            f"COPY perm TO '{(warehouse_dir / 'fossils_permissive.parquet').as_posix()}' "
            + "(FORMAT PARQUET, COMPRESSION ZSTD)"
        )

    with pytest.raises(ValueError, match="PERMISSIVE_SPDX_ALLOWLIST"):
        _ = publish_dataset.validate_warehouse(warehouse_dir)


def test_publish_dataset_dry_run_and_mocked_zenodo_hf(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    build_synthetic_warehouse(warehouse_dir)
    _add_remaining_required_tables(warehouse_dir)

    dry_res = publish_dataset.publish_dataset(
        warehouse_dir=warehouse_dir,
        tag="v2026.Q4",
        dry_run=True,
    )
    assert dry_res["dry_run"] is True
    assert dry_res["tables"] == 5
    release_dir = Path(cast(str, dry_res["release_dir"]))
    assert (release_dir / "datapackage.json").exists()
    assert (release_dir / "README.md").exists()

    dp = cast(dict[str, object], json.loads((release_dir / "datapackage.json").read_text(encoding="utf-8")))
    resources = cast(list[dict[str, object]], dp["resources"])
    assert len(resources) == 5
    assert all(cast(str, r["hash"]).startswith("sha256:") for r in resources)

    seen_urls: list[str] = []

    def fake_http(method: str, url: str, _body: bytes | None, _headers: dict[str, str]) -> dict[str, object]:
        seen_urls.append(f"{method} {url}")
        if url.endswith("/deposit/depositions"):
            return {"id": 999, "links": {"bucket": "https://sandbox.zenodo.org/api/files/bucket-1"}}
        if url.endswith("/actions/publish"):
            return {"id": 999, "doi": "10.5072/zenodo.999"}
        return {"id": 999}

    uploaded_readme: dict[str, str] = {}

    def fake_hf_upload(bundle_dir: Path, hf_repo_id: str, tag: str, _token: str, private: bool) -> str:
        assert tag == "v2026.Q4"
        assert private is True
        uploaded_readme["text"] = (bundle_dir / "README.md").read_text(encoding="utf-8")
        return f"https://huggingface.co/datasets/{hf_repo_id}"

    live_res = publish_dataset.publish_dataset(
        warehouse_dir=warehouse_dir,
        release_dir=tmp_path / "live_release",
        tag="v2026.Q4",
        dry_run=False,
        sandbox=True,
        zenodo_token="z-tok",
        hf_token="hf-tok",
        http_fn=fake_http,
        hf_upload_fn=fake_hf_upload,
    )
    assert live_res["zenodo_doi"] == "10.5072/zenodo.999"
    assert live_res["hf_url"] == "https://huggingface.co/datasets/AsifSayyed/theseus-warehouse"
    assert "10.5072/zenodo.999" in uploaded_readme["text"]
    assert any("sandbox.zenodo.org" in call for call in seen_urls)


def test_publish_dataset_split_zenodo_newversion_then_hf_only(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    build_synthetic_warehouse(warehouse_dir)
    with duckdb.connect() as conn:
        _ = conn.execute(
            "CREATE TABLE deps (repo_id VARCHAR, snapshot_date VARCHAR, commit_hash VARCHAR, "
            + "ecosystem VARCHAR, manifest_path VARCHAR, package VARCHAR, version_spec VARCHAR, dep_kind VARCHAR)"
        )
        _ = conn.execute(
            "INSERT INTO deps VALUES ('org/pre-0', '2020-01', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', "
            + "'pypi', 'pyproject.toml', 'ruff', '>=0.5', 'dev')"
        )
        _ = conn.execute(
            f"COPY deps TO '{(warehouse_dir / 'dependencies.parquet').as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
        _ = conn.execute(
            "CREATE TABLE fossils (repo_id VARCHAR, fossil_type VARCHAR, timestamp BIGINT, year INTEGER, "
            + "file_path VARCHAR, file_category VARCHAR, commit_sha VARCHAR, line_number INTEGER)"
        )
        _ = conn.execute(
            "INSERT INTO fossils VALUES ('org/pre-0', 'genesis', 1000, 2020, 'src/app.py', 'source', "
            + "'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 1)"
        )
        _ = conn.execute(
            f"COPY fossils TO '{(warehouse_dir / 'fossils_metadata.parquet').as_posix()}' "
            + "(FORMAT PARQUET, COMPRESSION ZSTD)"
        )

    calls: list[tuple[str, str]] = []

    def fake_http(method: str, url: str, _body: bytes | None, _headers: dict[str, str]) -> dict[str, object]:
        calls.append((method, url))
        if method == "POST" and url.endswith("/12345/actions/newversion"):
            return {"links": {"latest_draft": "https://sandbox.zenodo.org/api/deposit/depositions/12346"}}
        if method == "GET" and url.endswith("/deposit/depositions/12346"):
            return {
                "id": 12346,
                "links": {"bucket": "https://sandbox.zenodo.org/api/files/bucket-new"},
                "files": [{"id": "old-file-1"}],
            }
        if method == "POST" and url.endswith("/12346/actions/publish"):
            return {"id": 12346, "doi": "10.5072/zenodo.12346"}
        return {"id": 12346}

    def fail_if_called(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("hf_upload_fn should not be called in zenodo_only mode")

    zen_res = publish_dataset.publish_dataset(
        warehouse_dir=warehouse_dir,
        release_dir=tmp_path / "zen_only",
        tag="v2027.Q1",
        dry_run=False,
        sandbox=True,
        zenodo_token="z-tok",
        http_fn=fake_http,
        hf_upload_fn=fail_if_called,
        publish_zenodo=True,
        publish_hf=False,
        zenodo_record_id="12345",
    )
    assert zen_res["zenodo_doi"] == "10.5072/zenodo.12346"
    assert zen_res["hf_url"] is None
    assert ("DELETE", "https://sandbox.zenodo.org/api/deposit/depositions/12346/files/old-file-1") in calls

    hf_readme: dict[str, str] = {}

    def fake_hf_only(bundle_dir: Path, hf_repo_id: str, _tag: str, _token: str, private: bool) -> str:
        assert private is False
        hf_readme["text"] = (bundle_dir / "README.md").read_text(encoding="utf-8")
        return f"https://huggingface.co/datasets/{hf_repo_id}"

    hf_res = publish_dataset.publish_dataset(
        warehouse_dir=warehouse_dir,
        release_dir=tmp_path / "hf_only",
        tag="v2027.Q1",
        dry_run=False,
        private_hf=False,
        hf_token="hf-tok",
        hf_upload_fn=fake_hf_only,
        publish_zenodo=False,
        publish_hf=True,
        zenodo_doi_override="10.5072/zenodo.12346",
    )
    assert hf_res["hf_url"] == "https://huggingface.co/datasets/AsifSayyed/theseus-warehouse"
    assert "10.5072/zenodo.12346" in hf_readme["text"]


def test_auto_zenodo_record_discovery_and_observatory_staging(tmp_path: Path) -> None:
    warehouse_dir = tmp_path / "warehouse"
    build_synthetic_warehouse(warehouse_dir)
    with duckdb.connect() as conn:
        _ = conn.execute(
            "CREATE TABLE deps (repo_id VARCHAR, snapshot_date VARCHAR, commit_hash VARCHAR, "
            + "ecosystem VARCHAR, manifest_path VARCHAR, package VARCHAR, version_spec VARCHAR, dep_kind VARCHAR)"
        )
        _ = conn.execute(
            "INSERT INTO deps VALUES ('org/pre-0', '2020-01', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', "
            + "'pypi', 'pyproject.toml', 'ruff', '>=0.5', 'dev')"
        )
        _ = conn.execute(
            f"COPY deps TO '{(warehouse_dir / 'dependencies.parquet').as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
        _ = conn.execute(
            "CREATE TABLE fossils (repo_id VARCHAR, fossil_type VARCHAR, timestamp BIGINT, year INTEGER, "
            + "file_path VARCHAR, file_category VARCHAR, commit_sha VARCHAR, line_number INTEGER)"
        )
        _ = conn.execute(
            "INSERT INTO fossils VALUES ('org/pre-0', 'genesis', 1000, 2020, 'src/app.py', 'source', "
            + "'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 1)"
        )
        _ = conn.execute(
            f"COPY fossils TO '{(warehouse_dir / 'fossils_metadata.parquet').as_posix()}' "
            + "(FORMAT PARQUET, COMPRESSION ZSTD)"
        )

    obs_dir = warehouse_dir / "observatory_export"
    obs_dir.mkdir(parents=True, exist_ok=True)
    _ = (obs_dir / "index.json").write_text('{"ok":true}', encoding="utf-8")

    seen: list[str] = []

    def fake_http(method: str, url: str, _body: bytes | None, _headers: dict[str, str]) -> dict[str, object]:
        seen.append(f"{method} {url}")
        if method == "GET" and "status=published" in url:
            return {"items": [{"id": 777, "title": "The Theseus Index Dataset (v2026.Q4)"}]}
        if method == "POST" and url.endswith("/777/actions/newversion"):
            return {"links": {"latest_draft": "https://sandbox.zenodo.org/api/deposit/depositions/778"}}
        if method == "GET" and url.endswith("/deposit/depositions/778"):
            return {"id": 778, "links": {"bucket": "https://sandbox.zenodo.org/api/files/bucket-778"}, "files": []}
        if method == "POST" and url.endswith("/778/actions/publish"):
            return {"id": 778, "doi": "10.5072/zenodo.778"}
        return {"id": 778}

    staged_obs: list[bool] = []

    def fake_hf(bundle_dir: Path, hf_repo_id: str, _tag: str, _token: str, _private: bool) -> str:
        staged_obs.append((bundle_dir / "observatory_export" / "index.json").exists())
        return f"https://huggingface.co/datasets/{hf_repo_id}"

    res = publish_dataset.publish_dataset(
        warehouse_dir=warehouse_dir,
        release_dir=tmp_path / "auto_release",
        tag="v2027.Q1",
        dry_run=False,
        sandbox=True,
        zenodo_token="z-tok",
        hf_token="hf-tok",
        http_fn=fake_http,
        hf_upload_fn=fake_hf,
        auto_zenodo_record=True,
        include_observatory=True,
    )
    assert res["zenodo_doi"] == "10.5072/zenodo.778"
    assert staged_obs == [True]
    assert any("/777/actions/newversion" in c for c in seen)

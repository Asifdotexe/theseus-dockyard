"""Validate, package, and publish versioned Parquet datasets to Zenodo and Hugging Face."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import shutil
import sys
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

import duckdb
from dotenv import load_dotenv
from huggingface_hub import HfApi

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import build_warehouse

JsonDict = dict[str, object]
HttpRequestFn = Callable[[str, str, bytes | None, dict[str, str]], JsonDict]

REQUIRED_TABLES: tuple[str, ...] = (
    "repos_metadata.parquet",
    "snapshots.parquet",
    "snapshot_activity.parquet",
    "dependencies.parquet",
    "fossils_metadata.parquet",
)
OPTIONAL_TABLES: tuple[str, ...] = ("fossils_permissive.parquet",)
ZENODO_PROD_API = "https://zenodo.org/api"
ZENODO_SANDBOX_API = "https://sandbox.zenodo.org/api"


@dataclass(frozen=True)
class TableSummary:
    """Validated metadata and checksum for a single Parquet dataset table."""

    filename: str
    path: Path
    row_count: int
    size_bytes: int
    sha256: str
    columns: tuple[tuple[str, str], ...]


def _default_tag() -> str:
    now = datetime.now(timezone.utc)
    quarter = (now.month - 1) // 3 + 1
    return f"v{now.year}.Q{quarter}"


def _as_dict(value: object) -> JsonDict:
    return cast(JsonDict, value) if isinstance(value, dict) else {}


def _as_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _as_int(value: object, default: int = 0) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_warehouse(warehouse_dir: Path) -> list[TableSummary]:
    """Run pre-publish DuckDB integrity, schema, and license gates on Parquet tables.

    :param warehouse_dir: Directory containing consolidated Parquet tables.
    """
    for table_name in REQUIRED_TABLES:
        table_path = warehouse_dir / table_name
        if not table_path.exists():
            raise FileNotFoundError(f"Missing required Parquet table: {table_path}")

    candidate_tables = list(REQUIRED_TABLES)
    for opt_name in OPTIONAL_TABLES:
        if (warehouse_dir / opt_name).exists():
            candidate_tables.append(opt_name)

    summaries: list[TableSummary] = []
    with duckdb.connect() as conn:
        for table_name in candidate_tables:
            table_path = warehouse_dir / table_name
            posix = table_path.as_posix()
            desc_rows = cast(
                list[tuple[object, ...]],
                conn.execute(f"DESCRIBE SELECT * FROM '{posix}'").fetchall(),
            )
            columns = tuple((_as_str(r[0]), _as_str(r[1])) for r in desc_rows)
            col_names = {c[0] for c in columns}

            if "repo_id" not in col_names:
                raise ValueError(f"{table_name} is missing required column 'repo_id'")

            count_row = cast(
                tuple[object, ...] | None,
                conn.execute(
                    f"SELECT COUNT(*), COUNT(*) FILTER (WHERE repo_id IS NULL OR repo_id = '') FROM '{posix}'"
                ).fetchone(),
            )
            row_count = _as_int(count_row[0] if count_row else 0)
            null_repo_ids = _as_int(count_row[1] if count_row else 0)
            if row_count == 0:
                raise ValueError(f"{table_name} has 0 rows; refusing to publish empty table")
            if null_repo_ids > 0:
                raise ValueError(f"{table_name} contains {null_repo_ids} null/empty repo_id rows")

            if table_name == "fossils_metadata.parquet" and "content" in col_names:
                raise ValueError("fossils_metadata.parquet must not contain a 'content' column")

            if table_name == "fossils_permissive.parquet":
                allowlist_sql = ", ".join(f"'{spdx}'" for spdx in sorted(build_warehouse.PERMISSIVE_SPDX_ALLOWLIST))
                meta_posix = (warehouse_dir / "repos_metadata.parquet").as_posix()
                bad_rows = cast(
                    tuple[object, ...] | None,
                    conn.execute(
                        f"""
                        SELECT COUNT(*)
                        FROM '{posix}' f
                        LEFT JOIN '{meta_posix}' m ON f.repo_id = m.repo_id
                        WHERE m.spdx_id IS NULL OR m.spdx_id NOT IN ({allowlist_sql})
                        """
                    ).fetchone(),
                )
                bad_count = _as_int(bad_rows[0] if bad_rows else 0)
                if bad_count > 0:
                    raise ValueError(
                        f"fossils_permissive.parquet contains {bad_count} rows outside PERMISSIVE_SPDX_ALLOWLIST"
                    )

            summaries.append(
                TableSummary(
                    filename=table_name,
                    path=table_path,
                    row_count=row_count,
                    size_bytes=table_path.stat().st_size,
                    sha256=_sha256_file(table_path),
                    columns=columns,
                )
            )

    return summaries


def build_datapackage(tag: str, summaries: list[TableSummary]) -> JsonDict:
    """Build Frictionless ``datapackage.json`` metadata from validated Parquet summaries."""
    resources: list[JsonDict] = []
    for summary in summaries:
        resources.append(
            {
                "name": summary.filename.removesuffix(".parquet"),
                "path": summary.filename,
                "format": "parquet",
                "mediatype": "application/vnd.apache.parquet",
                "bytes": summary.size_bytes,
                "hash": f"sha256:{summary.sha256}",
                "rows": summary.row_count,
                "schema": {
                    "fields": [{"name": col_name, "type": col_type} for col_name, col_type in summary.columns],
                },
            }
        )
    return {
        "name": "theseus-warehouse",
        "title": f"The Theseus Index Dataset ({tag})",
        "version": tag,
        "licenses": [{"name": "CC-BY-4.0", "title": "Creative Commons Attribution 4.0"}],
        "resources": resources,
    }


def build_dataset_card(tag: str, summaries: list[TableSummary], zenodo_doi: str | None = None) -> str:
    """Build Hugging Face YAML Dataset Card ``README.md`` with schema and DOI metadata."""
    configs_lines: list[str] = ["configs:"]
    for summary in summaries:
        cfg_name = summary.filename.removesuffix(".parquet")
        configs_lines.append(f"  - config_name: {cfg_name}")
        configs_lines.append("    data_files:")
        configs_lines.append("      - split: train")
        configs_lines.append(f"        path: {summary.filename}")

    doi_line = (
        f"- **Zenodo DOI:** [{zenodo_doi}](https://doi.org/{zenodo_doi})"
        if zenodo_doi
        else "- **Zenodo DOI:** Pending release"
    )
    lines: list[str] = [
        "---",
        "license: cc-by-4.0",
        "pretty_name: The Theseus Index Dataset",
        "task_categories:",
        "  - tabular-classification",
        "tags:",
        "  - software-engineering",
        "  - git-blame",
        "  - code-entropy",
        "  - survival-analysis",
        *configs_lines,
        "---",
        "",
        f"# The Theseus Index Dataset ({tag})",
        "",
        "Monthly `git blame` cohort survival, commit activity, dependency manifests, and code fossil "
        + "metadata across stratified open-source repositories (The Theseus Index).",
        "",
        "## Release Metadata",
        f"- **Version:** `{tag}`",
        doi_line,
        "- **Author:** Asif Sayyed ([hello@sayyedasif.com](mailto:hello@sayyedasif.com))",
        "",
        "## Tables & Checksums",
        "| Table | Rows | Size (MB) | SHA-256 (prefix) |",
        "| :--- | ---: | ---: | :--- |",
    ]
    for summary in summaries:
        mb = summary.size_bytes / (1024 * 1024)
        lines.append(f"| `{summary.filename}` | {summary.row_count:,} | {mb:.2f} | `{summary.sha256[:16]}...` |")
    lines.append("")
    return "\n".join(lines)


def _default_http_request(
    method: str,
    url: str,
    body: bytes | None,
    headers: dict[str, str],
) -> JsonDict:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with cast(http.client.HTTPResponse, urllib.request.urlopen(req, timeout=120)) as resp:  # noqa: S310
        raw = resp.read().decode("utf-8")
        return _as_dict(cast(object, json.loads(raw))) if raw.strip() else {}


def publish_to_zenodo(
    files: list[Path],
    tag: str,
    token: str,
    sandbox: bool = True,
    http_fn: HttpRequestFn = _default_http_request,
) -> str:
    """Create a Zenodo deposition, upload release files, publish, and return the minted DOI."""
    base_api = ZENODO_SANDBOX_API if sandbox else ZENODO_PROD_API
    auth_headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    deposition = http_fn("POST", f"{base_api}/deposit/depositions", b"{}", auth_headers)
    dep_id = _as_int(deposition.get("id"))
    links = _as_dict(deposition.get("links"))
    bucket_url = _as_str(links.get("bucket"))
    if dep_id <= 0 or not bucket_url:
        raise RuntimeError(f"Unexpected Zenodo deposition response: {deposition}")

    metadata_payload = {
        "metadata": {
            "title": f"The Theseus Index Dataset ({tag})",
            "upload_type": "dataset",
            "description": (
                "Empirical monthly git-blame code survival, hypothesis evaluation inputs, and repository "
                "telemetry across stratified open-source projects (The Theseus Index)."
            ),
            "creators": [{"name": "Sayyed, Asif", "affiliation": "theseus-dockyard"}],
            "version": tag,
            "license": "cc-by-4.0",
        }
    }
    _ = http_fn(
        "PUT",
        f"{base_api}/deposit/depositions/{dep_id}",
        json.dumps(metadata_payload).encode("utf-8"),
        auth_headers,
    )

    for file_path in files:
        upload_headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream"}
        _ = http_fn("PUT", f"{bucket_url}/{file_path.name}", file_path.read_bytes(), upload_headers)

    published = http_fn("POST", f"{base_api}/deposit/depositions/{dep_id}/actions/publish", b"", auth_headers)
    doi = _as_str(published.get("doi"))
    if not doi:
        doi = _as_str(_as_dict(published.get("metadata")).get("prereserve_doi"))
    return doi or f"zenodo.{dep_id}"


def publish_to_huggingface(
    bundle_dir: Path,
    hf_repo_id: str,
    tag: str,
    token: str,
    private: bool = True,
) -> str:
    """Upload the packaged Parquet dataset and Dataset Card to Hugging Face Hub."""
    api = HfApi(token=token)
    _ = api.create_repo(repo_id=hf_repo_id, repo_type="dataset", private=private, exist_ok=True)
    _ = api.upload_folder(
        folder_path=str(bundle_dir),
        repo_id=hf_repo_id,
        repo_type="dataset",
        commit_message=f"Release {tag}",
    )
    _ = api.create_tag(repo_id=hf_repo_id, repo_type="dataset", tag=tag, exist_ok=True)
    return f"https://huggingface.co/datasets/{hf_repo_id}"


def publish_dataset(
    warehouse_dir: Path | None = None,
    release_dir: Path | None = None,
    tag: str | None = None,
    hf_repo_id: str = "Asifdotexe/theseus-warehouse",
    dry_run: bool = False,
    sandbox: bool = True,
    private_hf: bool = True,
    zenodo_token: str = "",
    hf_token: str = "",
    http_fn: HttpRequestFn = _default_http_request,
    hf_upload_fn: Callable[[Path, str, str, str, bool], str] = publish_to_huggingface,
) -> JsonDict:
    """Validate, package, and optionally publish a versioned Parquet release."""
    resolved_warehouse = warehouse_dir or Path("warehouse")
    resolved_tag = tag or _default_tag()
    resolved_release = release_dir or (resolved_warehouse / "release" / resolved_tag)

    summaries = validate_warehouse(resolved_warehouse)
    resolved_release.mkdir(parents=True, exist_ok=True)

    staged_files: list[Path] = []
    for summary in summaries:
        dst = resolved_release / summary.filename
        if dst.resolve() != summary.path.resolve():
            _ = shutil.copy2(summary.path, dst)
        staged_files.append(dst)

    datapackage = build_datapackage(resolved_tag, summaries)
    datapackage_path = resolved_release / "datapackage.json"
    _ = datapackage_path.write_text(json.dumps(datapackage, indent=2), encoding="utf-8")
    staged_files.append(datapackage_path)

    readme_path = resolved_release / "README.md"
    _ = readme_path.write_text(build_dataset_card(resolved_tag, summaries, zenodo_doi=None), encoding="utf-8")

    zenodo_doi: str | None = None
    hf_url: str | None = None
    if not dry_run:
        if not zenodo_token or not hf_token:
            raise ValueError("ZENODO_TOKEN and HF_TOKEN must be set unless --dry-run is used")
        zenodo_doi = publish_to_zenodo(
            [*staged_files, readme_path],
            tag=resolved_tag,
            token=zenodo_token,
            sandbox=sandbox,
            http_fn=http_fn,
        )
        _ = readme_path.write_text(build_dataset_card(resolved_tag, summaries, zenodo_doi=zenodo_doi), encoding="utf-8")
        hf_url = hf_upload_fn(resolved_release, hf_repo_id, resolved_tag, hf_token, private_hf)

    return {
        "tag": resolved_tag,
        "release_dir": str(resolved_release),
        "tables": len(summaries),
        "total_rows": sum(s.row_count for s in summaries),
        "dry_run": dry_run,
        "zenodo_doi": zenodo_doi,
        "hf_url": hf_url,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for dataset publishing."""
    parser = argparse.ArgumentParser(description="Validate and publish Parquet dataset to Zenodo and Hugging Face.")
    _ = parser.add_argument("--warehouse-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument("--release-dir", type=Path, default=None)
    _ = parser.add_argument("--tag", type=str, default=None)
    _ = parser.add_argument("--hf-repo-id", type=str, default="Asifdotexe/theseus-warehouse")
    _ = parser.add_argument("--dry-run", action="store_true")
    _ = parser.add_argument("--public-hf", action="store_true")
    return parser.parse_args(argv)


def main() -> int:
    """Run dataset validation and release CLI."""
    _ = load_dotenv()
    args = parse_args()
    sandbox = os.getenv("ZENODO_SANDBOX", "1").strip() not in {"0", "false", "False"}
    zenodo_token = os.getenv("ZENODO_TOKEN", "").strip()
    hf_token = os.getenv("HF_TOKEN", "").strip()

    try:
        result = publish_dataset(
            warehouse_dir=cast(Path, args.warehouse_dir),
            release_dir=cast(Path | None, args.release_dir),
            tag=cast(str | None, args.tag),
            hf_repo_id=cast(str, args.hf_repo_id),
            dry_run=bool(cast(object, args.dry_run)),
            sandbox=sandbox,
            private_hf=not bool(cast(object, args.public_hf)),
            zenodo_token=zenodo_token,
            hf_token=hf_token,
        )
    except (FileNotFoundError, ValueError, RuntimeError, duckdb.Error) as error:
        print(f"[FAIL] Dataset publish failed: {error}", file=sys.stderr)
        return 1

    mode = "DRY RUN" if result["dry_run"] else "PUBLISHED"
    print(
        f"[OK]   {mode} {result['tag']}: {result['tables']} tables "
        + f"({result['total_rows']} rows) -> {result['release_dir']}"
    )
    if result["zenodo_doi"]:
        print(f"[OK]   Zenodo DOI: {result['zenodo_doi']}")
    if result["hf_url"]:
        print(f"[OK]   Hugging Face: {result['hf_url']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

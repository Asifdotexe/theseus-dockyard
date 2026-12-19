"""Validate, package, and publish versioned Parquet datasets to Zenodo and Hugging Face."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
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
OPTIONAL_TABLES: tuple[str, ...] = ("fossils_permissive.parquet", "ai_commits.parquet")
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


def _curl_put_file(url: str, file_path: Path, token: str) -> None:
    """Upload a file via system curl (Schannel/TLS) to avoid Python SSL buffer aborts on Windows."""
    curl_bin = shutil.which("curl.exe") or shutil.which("curl")
    if curl_bin is None:
        raise RuntimeError("curl binary not found")
    cfg = f'header = "Authorization: Bearer {token}"\nheader = "Content-Type: application/octet-stream"\n'
    res = subprocess.run(
        [
            curl_bin,
            "-sS",
            "-f",
            "--retry",
            "4",
            "--retry-delay",
            "5",
            "-K",
            "-",
            "-X",
            "PUT",
            "--upload-file",
            str(file_path),
            url,
        ],
        input=cfg,
        text=True,
        capture_output=True,
        timeout=600,
    )
    if res.returncode != 0:
        raise RuntimeError(f"curl upload failed for {file_path.name}: {res.stderr.strip() or res.stdout.strip()}")


def _stream_https_request(
    method: str,
    url: str,
    body: bytes | None,
    headers: dict[str, str],
) -> JsonDict:
    parsed = urllib.parse.urlsplit(url)
    target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    conn = http.client.HTTPSConnection(parsed.netloc, timeout=60)
    try:
        req_headers = {"User-Agent": "theseus-dockyard/0.1.0", **headers}
        if body is not None:
            req_headers["Content-Length"] = str(len(body))
        conn.putrequest(method, target)
        for key, val in req_headers.items():
            conn.putheader(key, val)
        conn.endheaders()
        if body:
            chunk_size = 65_536
            for offset in range(0, len(body), chunk_size):
                conn.send(body[offset : offset + chunk_size])
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        if resp.status >= 400:
            raise urllib.error.HTTPError(url, resp.status, resp.reason, resp.headers, None)
        if not raw.strip():
            return {}
        parsed_json: object = json.loads(raw)
        if isinstance(parsed_json, list):
            return {"items": parsed_json}
        return _as_dict(parsed_json)
    finally:
        conn.close()


def _default_http_request(
    method: str,
    url: str,
    body: bytes | None,
    headers: dict[str, str],
) -> JsonDict:
    max_attempts = 6
    for attempt in range(max_attempts):
        try:
            return _stream_https_request(method, url, body, headers)
        except urllib.error.HTTPError as err:
            if err.code in {429, 502, 503, 504} and attempt < max_attempts - 1:
                retry_after = err.headers.get("Retry-After") if err.headers else None
                delay = float(retry_after) if retry_after and retry_after.isdigit() else min(60.0, 5.0 * (2**attempt))
                time.sleep(delay)
                continue
            raise
        except (urllib.error.URLError, OSError, http.client.HTTPException):
            if attempt < max_attempts - 1:
                time.sleep(min(60.0, 5.0 * (2**attempt)))
                continue
            raise
    return {}


def find_latest_zenodo_record_id(
    token: str,
    sandbox: bool = True,
    title_prefix: str = "The Theseus Index Dataset",
    http_fn: HttpRequestFn = _default_http_request,
) -> str | None:
    """Return the most recent published Zenodo deposition ID matching ``title_prefix``, if any."""
    base_api = ZENODO_SANDBOX_API if sandbox else ZENODO_PROD_API
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    resp = http_fn(
        "GET",
        f"{base_api}/deposit/depositions?status=published&sort=mostrecent&size=25",
        None,
        headers,
    )
    items = resp.get("items")
    if not isinstance(items, list):
        return None
    for item in items:
        rec = _as_dict(item)
        title = _as_str(rec.get("title")) or _as_str(_as_dict(rec.get("metadata")).get("title"))
        rec_id = _as_int(rec.get("id"))
        if rec_id > 0 and title.startswith(title_prefix):
            return str(rec_id)
    return None


def publish_to_zenodo(
    files: list[Path],
    tag: str,
    token: str,
    sandbox: bool = True,
    http_fn: HttpRequestFn = _default_http_request,
    record_id: str | None = None,
) -> str:
    """Create or version a Zenodo deposition, upload release files, publish, and return the minted DOI."""
    base_api = ZENODO_SANDBOX_API if sandbox else ZENODO_PROD_API
    auth_headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    if record_id:
        nv = http_fn("POST", f"{base_api}/deposit/depositions/{record_id}/actions/newversion", b"{}", auth_headers)
        latest_draft_url = _as_str(_as_dict(nv.get("links")).get("latest_draft"))
        if not latest_draft_url:
            raise RuntimeError(f"Unexpected Zenodo newversion response: {nv}")
        deposition = http_fn("GET", latest_draft_url, None, auth_headers)
    else:
        deposition = http_fn("POST", f"{base_api}/deposit/depositions", b"{}", auth_headers)

    dep_id = _as_int(deposition.get("id"))
    links = _as_dict(deposition.get("links"))
    bucket_url = _as_str(links.get("bucket"))
    if dep_id <= 0 or not bucket_url:
        raise RuntimeError(f"Unexpected Zenodo deposition response: {deposition}")

    if record_id:
        existing_files = deposition.get("files")
        if isinstance(existing_files, list):
            for old_file in existing_files:
                file_id = _as_str(_as_dict(old_file).get("id"))
                if file_id:
                    _ = http_fn(
                        "DELETE", f"{base_api}/deposit/depositions/{dep_id}/files/{file_id}", None, auth_headers
                    )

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

    for idx, file_path in enumerate(files):
        if idx > 0 and http_fn is _default_http_request:
            time.sleep(1.0)
        size_mb = file_path.stat().st_size / (1024 * 1024)
        print(f"[INFO] Uploading {file_path.name} ({size_mb:.2f} MB) to Zenodo...", flush=True)
        if http_fn is _default_http_request and (shutil.which("curl.exe") or shutil.which("curl")):
            _curl_put_file(f"{bucket_url}/{file_path.name}", file_path, token)
        else:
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
    hf_repo_id: str = "AsifSayyed/theseus-warehouse",
    dry_run: bool = False,
    sandbox: bool = True,
    private_hf: bool = True,
    zenodo_token: str = "",
    hf_token: str = "",
    http_fn: HttpRequestFn = _default_http_request,
    hf_upload_fn: Callable[[Path, str, str, str, bool], str] = publish_to_huggingface,
    *,
    publish_zenodo: bool = True,
    publish_hf: bool = True,
    zenodo_record_id: str | None = None,
    auto_zenodo_record: bool = False,
    zenodo_doi_override: str | None = None,
    include_observatory: bool = False,
) -> JsonDict:
    """Validate, package, and optionally publish a versioned Parquet release."""
    if not publish_zenodo and not publish_hf:
        raise ValueError("At least one target (Zenodo or Hugging Face) must be enabled")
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

    zenodo_doi: str | None = zenodo_doi_override.strip() if zenodo_doi_override else None
    hf_url: str | None = None
    readme_path = resolved_release / "README.md"
    _ = readme_path.write_text(build_dataset_card(resolved_tag, summaries, zenodo_doi=zenodo_doi), encoding="utf-8")

    if not dry_run:
        if publish_zenodo:
            if not zenodo_token:
                raise ValueError("ZENODO_TOKEN must be set when publishing to Zenodo")
            effective_record_id = zenodo_record_id.strip() if zenodo_record_id else None
            if not effective_record_id and auto_zenodo_record:
                effective_record_id = find_latest_zenodo_record_id(
                    token=zenodo_token,
                    sandbox=sandbox,
                    http_fn=http_fn,
                )
            zenodo_doi = publish_to_zenodo(
                [*staged_files, readme_path],
                tag=resolved_tag,
                token=zenodo_token,
                sandbox=sandbox,
                http_fn=http_fn,
                record_id=effective_record_id,
            )
            _ = readme_path.write_text(
                build_dataset_card(resolved_tag, summaries, zenodo_doi=zenodo_doi),
                encoding="utf-8",
            )
        if publish_hf:
            if not hf_token:
                raise ValueError("HF_TOKEN must be set when publishing to Hugging Face")
            obs_src = resolved_warehouse / "observatory_export"
            if include_observatory and obs_src.exists():
                obs_dst = resolved_release / "observatory_export"
                if obs_dst.exists():
                    shutil.rmtree(obs_dst)
                _ = shutil.copytree(obs_src, obs_dst)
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
    _ = parser.add_argument("--hf-repo-id", type=str, default="AsifSayyed/theseus-warehouse")
    _ = parser.add_argument("--dry-run", action="store_true")
    _ = parser.add_argument("--public-hf", action="store_true")
    _ = parser.add_argument("--zenodo-only", action="store_true")
    _ = parser.add_argument("--hf-only", action="store_true")
    _ = parser.add_argument("--zenodo-record-id", type=str, default=None)
    _ = parser.add_argument("--auto-zenodo-record", action="store_true")
    _ = parser.add_argument("--zenodo-doi", type=str, default=None)
    _ = parser.add_argument("--zenodo-sandbox", type=str, default=None)
    _ = parser.add_argument("--include-observatory", action="store_true")
    return parser.parse_args(argv)


def main() -> int:
    """Run dataset validation and release CLI."""
    _ = load_dotenv()
    args = parse_args()
    if bool(cast(object, args.zenodo_only)) and bool(cast(object, args.hf_only)):
        print("[FAIL] --zenodo-only and --hf-only are mutually exclusive.", file=sys.stderr)
        return 1
    sandbox_raw = cast(str | None, args.zenodo_sandbox)
    sandbox_val = sandbox_raw if sandbox_raw is not None else os.getenv("ZENODO_SANDBOX", "1")
    sandbox = sandbox_val.strip() not in {"0", "false", "False"}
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
            publish_zenodo=not bool(cast(object, args.hf_only)),
            publish_hf=not bool(cast(object, args.zenodo_only)),
            zenodo_record_id=cast(str | None, args.zenodo_record_id),
            auto_zenodo_record=bool(cast(object, args.auto_zenodo_record)),
            zenodo_doi_override=cast(str | None, args.zenodo_doi),
            include_observatory=bool(cast(object, args.include_observatory)),
        )
    except (
        FileNotFoundError,
        ValueError,
        RuntimeError,
        duckdb.Error,
        urllib.error.URLError,
        OSError,
    ) as error:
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

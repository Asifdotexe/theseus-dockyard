"""Consolidate per-repo raw JSONL/JSON outputs into Zstd Parquet tables via DuckDB."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import cast

import duckdb

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

JsonDict = dict[str, object]

PERMISSIVE_SPDX_ALLOWLIST = frozenset(
    {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "CC0-1.0", "Unlicense"}
)

EXPECTED_SCHEMAS: dict[str, dict[str, str]] = {
    "snapshots.parquet": {
        "repo_id": "VARCHAR",
        "snapshot_date": "VARCHAR",
        "commit_hash": "VARCHAR",
        "commit_timestamp": "BIGINT",
        "file_category": "VARCHAR",
        "language": "VARCHAR",
        "author_year": "INTEGER",
        "line_count": "BIGINT",
        "file_count": "INTEGER",
    },
    "snapshot_activity.parquet": {
        "repo_id": "VARCHAR",
        "snapshot_date": "VARCHAR",
        "commits_in_month": "INTEGER",
        "unique_authors_in_month": "INTEGER",
        "lines_added_in_month": "BIGINT",
        "lines_deleted_in_month": "BIGINT",
        "files_changed_from_prev": "INTEGER",
        "max_single_commit_files": "INTEGER",
        "is_bulk_event_suspected": "BOOLEAN",
        "bot_commits_in_month": "INTEGER",
    },
    "dependencies.parquet": {
        "repo_id": "VARCHAR",
        "snapshot_date": "VARCHAR",
        "commit_hash": "VARCHAR",
        "ecosystem": "VARCHAR",
        "manifest_path": "VARCHAR",
        "package": "VARCHAR",
        "version_spec": "VARCHAR",
        "dep_kind": "VARCHAR",
    },
    "fossils_metadata.parquet": {
        "repo_id": "VARCHAR",
        "fossil_type": "VARCHAR",
        "timestamp": "BIGINT",
        "year": "VARCHAR",
        "file_path": "VARCHAR",
        "file_category": "VARCHAR",
        "commit_sha": "VARCHAR",
        "view_commit": "VARCHAR",
        "line_number": "INTEGER",
    },
}


def _repo_slug(repo_id: str) -> str:
    return repo_id.replace("/", "__").replace("\\", "__")


def _as_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def load_slug_metadata(manifest_path: Path) -> dict[str, tuple[str, str]]:
    """Load ``slug -> (repo_id, spdx_id)`` mapping from ``corpus_manifest.json``.

    :param manifest_path: Path to ``corpus_manifest.json``.
    """
    if not manifest_path.exists():
        return {}
    payload = cast(JsonDict, json.loads(manifest_path.read_text(encoding="utf-8")))
    raw_repos = payload.get("repos")
    if not isinstance(raw_repos, list):
        return {}

    mapping: dict[str, tuple[str, str]] = {}
    for raw_item in cast(list[object], raw_repos):
        if not isinstance(raw_item, dict):
            continue
        item = cast(JsonDict, raw_item)
        repo_id = _as_str(item.get("repo_id"))
        if not repo_id:
            continue
        spdx_id = _as_str(item.get("spdx_id"), "NOASSERTION")
        mapping[_repo_slug(repo_id)] = (repo_id, spdx_id)
    return mapping


def _register_slug_table(
    connection: duckdb.DuckDBPyConnection,
    slug_map: dict[str, tuple[str, str]],
) -> None:
    _ = connection.execute("CREATE TEMP TABLE slug_map (slug VARCHAR PRIMARY KEY, repo_id VARCHAR, spdx_id VARCHAR)")
    if slug_map:
        _ = connection.executemany(
            "INSERT INTO slug_map VALUES (?, ?, ?)",
            [(slug, repo_id, spdx_id) for slug, (repo_id, spdx_id) in slug_map.items()],
        )


def _export_snapshots(
    connection: duckdb.DuckDBPyConnection,
    raw_dir: Path,
    output_dir: Path,
) -> None:
    out_path = output_dir / "snapshots.parquet"
    files = sorted(raw_dir.glob("*_history.jsonl"))
    if not files:
        _ = connection.execute(
            f"""
            COPY (
                SELECT
                    NULL::VARCHAR AS repo_id,
                    NULL::VARCHAR AS snapshot_date,
                    NULL::VARCHAR AS commit_hash,
                    NULL::BIGINT AS commit_timestamp,
                    NULL::VARCHAR AS file_category,
                    NULL::VARCHAR AS language,
                    NULL::INTEGER AS author_year,
                    NULL::BIGINT AS line_count,
                    NULL::INTEGER AS file_count
                WHERE FALSE
            ) TO '{out_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )
        return

    bucket_struct = (
        "STRUCT(file_category VARCHAR, language VARCHAR, author_year INTEGER, line_count BIGINT, file_count INTEGER)[]"
    )
    glob_pattern = (raw_dir / "*_history.jsonl").as_posix()
    _ = connection.execute(
        f"""
        COPY (
            WITH raw_rows AS (
                SELECT
                    regexp_replace(regexp_extract(filename, '[^/\\\\]+$'), '_history\\.jsonl$', '') AS slug,
                    snapshot_date,
                    commit_hash,
                    commit_timestamp,
                    UNNEST(buckets) AS bucket
                FROM read_json(
                    '{glob_pattern}',
                    format='newline_delimited',
                    filename=true,
                    columns={{
                        'snapshot_date': 'VARCHAR',
                        'commit_hash': 'VARCHAR',
                        'commit_timestamp': 'BIGINT',
                        'buckets': '{bucket_struct}'
                    }}
                )
            )
            SELECT
                COALESCE(m.repo_id, replace(r.slug, '__', '/'))::VARCHAR AS repo_id,
                r.snapshot_date::VARCHAR AS snapshot_date,
                r.commit_hash::VARCHAR AS commit_hash,
                r.commit_timestamp::BIGINT AS commit_timestamp,
                r.bucket.file_category::VARCHAR AS file_category,
                r.bucket.language::VARCHAR AS language,
                r.bucket.author_year::INTEGER AS author_year,
                r.bucket.line_count::BIGINT AS line_count,
                r.bucket.file_count::INTEGER AS file_count
            FROM raw_rows r
            LEFT JOIN slug_map m ON r.slug = m.slug
        ) TO '{out_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )


def _export_activity(
    connection: duckdb.DuckDBPyConnection,
    raw_dir: Path,
    output_dir: Path,
) -> None:
    out_path = output_dir / "snapshot_activity.parquet"
    files = sorted(raw_dir.glob("*_activity.jsonl"))
    if not files:
        _ = connection.execute(
            f"""
            COPY (
                SELECT
                    NULL::VARCHAR AS repo_id,
                    NULL::VARCHAR AS snapshot_date,
                    NULL::INTEGER AS commits_in_month,
                    NULL::INTEGER AS unique_authors_in_month,
                    NULL::BIGINT AS lines_added_in_month,
                    NULL::BIGINT AS lines_deleted_in_month,
                    NULL::INTEGER AS files_changed_from_prev,
                    NULL::INTEGER AS max_single_commit_files,
                    NULL::BOOLEAN AS is_bulk_event_suspected,
                    NULL::INTEGER AS bot_commits_in_month
                WHERE FALSE
            ) TO '{out_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )
        return

    glob_pattern = (raw_dir / "*_activity.jsonl").as_posix()
    _ = connection.execute(
        f"""
        COPY (
            WITH raw_rows AS (
                SELECT
                    regexp_replace(regexp_extract(filename, '[^/\\\\]+$'), '_activity\\.jsonl$', '') AS slug,
                    * EXCLUDE (filename)
                FROM read_json(
                    '{glob_pattern}',
                    format='newline_delimited',
                    filename=true,
                    columns={{
                        'snapshot_date': 'VARCHAR',
                        'commits_in_month': 'INTEGER',
                        'unique_authors_in_month': 'INTEGER',
                        'lines_added_in_month': 'BIGINT',
                        'lines_deleted_in_month': 'BIGINT',
                        'files_changed_from_prev': 'INTEGER',
                        'max_single_commit_files': 'INTEGER',
                        'is_bulk_event_suspected': 'BOOLEAN',
                        'bot_commits_in_month': 'INTEGER'
                    }}
                )
            )
            SELECT
                COALESCE(m.repo_id, replace(r.slug, '__', '/'))::VARCHAR AS repo_id,
                r.snapshot_date::VARCHAR AS snapshot_date,
                r.commits_in_month::INTEGER AS commits_in_month,
                r.unique_authors_in_month::INTEGER AS unique_authors_in_month,
                r.lines_added_in_month::BIGINT AS lines_added_in_month,
                r.lines_deleted_in_month::BIGINT AS lines_deleted_in_month,
                r.files_changed_from_prev::INTEGER AS files_changed_from_prev,
                r.max_single_commit_files::INTEGER AS max_single_commit_files,
                r.is_bulk_event_suspected::BOOLEAN AS is_bulk_event_suspected,
                r.bot_commits_in_month::INTEGER AS bot_commits_in_month
            FROM raw_rows r
            LEFT JOIN slug_map m ON r.slug = m.slug
        ) TO '{out_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )


def _export_dependencies(
    connection: duckdb.DuckDBPyConnection,
    raw_dir: Path,
    output_dir: Path,
) -> None:
    out_path = output_dir / "dependencies.parquet"
    non_empty_files = [f.as_posix() for f in sorted(raw_dir.glob("*_deps.jsonl")) if f.stat().st_size > 0]
    if not non_empty_files:
        _ = connection.execute(
            f"""
            COPY (
                SELECT
                    NULL::VARCHAR AS repo_id,
                    NULL::VARCHAR AS snapshot_date,
                    NULL::VARCHAR AS commit_hash,
                    NULL::VARCHAR AS ecosystem,
                    NULL::VARCHAR AS manifest_path,
                    NULL::VARCHAR AS package,
                    NULL::VARCHAR AS version_spec,
                    NULL::VARCHAR AS dep_kind
                WHERE FALSE
            ) TO '{out_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )
        return

    files_literal = ", ".join(f"'{p}'" for p in non_empty_files)
    _ = connection.execute(
        f"""
        COPY (
            WITH raw_rows AS (
                SELECT
                    regexp_replace(regexp_extract(filename, '[^/\\\\]+$'), '_deps\\.jsonl$', '') AS slug,
                    * EXCLUDE (filename)
                FROM read_json(
                    [{files_literal}],
                    format='newline_delimited',
                    filename=true,
                    columns={{
                        'snapshot_date': 'VARCHAR',
                        'commit_hash': 'VARCHAR',
                        'ecosystem': 'VARCHAR',
                        'manifest_path': 'VARCHAR',
                        'package': 'VARCHAR',
                        'version_spec': 'VARCHAR',
                        'dep_kind': 'VARCHAR'
                    }}
                )
            )
            SELECT
                COALESCE(m.repo_id, replace(r.slug, '__', '/'))::VARCHAR AS repo_id,
                r.snapshot_date::VARCHAR AS snapshot_date,
                r.commit_hash::VARCHAR AS commit_hash,
                r.ecosystem::VARCHAR AS ecosystem,
                r.manifest_path::VARCHAR AS manifest_path,
                r.package::VARCHAR AS package,
                r.version_spec::VARCHAR AS version_spec,
                r.dep_kind::VARCHAR AS dep_kind
            FROM raw_rows r
            LEFT JOIN slug_map m ON r.slug = m.slug
        ) TO '{out_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )


def _export_fossils(
    connection: duckdb.DuckDBPyConnection,
    raw_dir: Path,
    output_dir: Path,
    export_permissive: bool,
) -> None:
    meta_path = output_dir / "fossils_metadata.parquet"
    files = sorted(raw_dir.glob("*_fossils.json"))
    if not files:
        _ = connection.execute(
            f"""
            COPY (
                SELECT
                    NULL::VARCHAR AS repo_id,
                    NULL::VARCHAR AS fossil_type,
                    NULL::BIGINT AS timestamp,
                    NULL::VARCHAR AS year,
                    NULL::VARCHAR AS file_path,
                    NULL::VARCHAR AS file_category,
                    NULL::VARCHAR AS commit_sha,
                    NULL::VARCHAR AS view_commit,
                    NULL::INTEGER AS line_number
                WHERE FALSE
            ) TO '{meta_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )
        return

    glob_pattern = (raw_dir / "*_fossils.json").as_posix()
    fossil_struct = (
        "STRUCT(timestamp BIGINT, file VARCHAR, file_category VARCHAR, content VARCHAR, "
        "year VARCHAR, commit VARCHAR, view_commit VARCHAR, line INTEGER)"
    )
    _ = connection.execute(
        f"""
        CREATE TEMP TABLE raw_fossils AS
        WITH loaded AS (
            SELECT
                regexp_replace(regexp_extract(filename, '[^/\\\\]+$'), '_fossils\\.json$', '') AS slug,
                genesis,
                survivor
            FROM read_json(
                '{glob_pattern}',
                filename=true,
                columns={{'genesis': '{fossil_struct}', 'survivor': '{fossil_struct}'}}
            )
        ),
        unpivoted AS (
            SELECT slug, 'genesis' AS fossil_type, genesis AS f FROM loaded
            UNION ALL
            SELECT slug, 'survivor' AS fossil_type, survivor AS f FROM loaded
        )
        SELECT
            COALESCE(m.repo_id, replace(u.slug, '__', '/'))::VARCHAR AS repo_id,
            COALESCE(m.spdx_id, 'NOASSERTION')::VARCHAR AS spdx_id,
            u.fossil_type::VARCHAR AS fossil_type,
            u.f.timestamp::BIGINT AS timestamp,
            u.f.year::VARCHAR AS year,
            u.f.file::VARCHAR AS file_path,
            COALESCE(u.f.file_category, 'other')::VARCHAR AS file_category,
            u.f.commit::VARCHAR AS commit_sha,
            u.f.view_commit::VARCHAR AS view_commit,
            u.f.line::INTEGER AS line_number,
            LEFT(COALESCE(u.f.content, ''), 200)::VARCHAR AS content
        FROM unpivoted u
        LEFT JOIN slug_map m ON u.slug = m.slug
        """
    )

    _ = connection.execute(
        f"""
        COPY (
            SELECT
                repo_id,
                fossil_type,
                timestamp,
                year,
                file_path,
                file_category,
                commit_sha,
                view_commit,
                line_number
            FROM raw_fossils
        ) TO '{meta_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )

    if export_permissive:
        perm_path = output_dir / "fossils_permissive.parquet"
        allowlist_sql = ", ".join(f"'{s}'" for s in sorted(PERMISSIVE_SPDX_ALLOWLIST))
        _ = connection.execute(
            f"""
            COPY (
                SELECT
                    repo_id,
                    spdx_id,
                    fossil_type,
                    timestamp,
                    year,
                    file_path,
                    file_category,
                    commit_sha,
                    view_commit,
                    line_number,
                    content
                FROM raw_fossils
                WHERE spdx_id IN ({allowlist_sql}) AND length(content) > 0
            ) TO '{perm_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
            """
        )


def validate_warehouse(output_dir: Path) -> dict[str, int]:
    """Validate Parquet schemas, non-null invariants, and zero raw-code leakage via DuckDB.

    :param output_dir: Directory containing exported Parquet tables.
    """
    row_counts: dict[str, int] = {}
    with duckdb.connect() as connection:
        for table_name, expected_cols in EXPECTED_SCHEMAS.items():
            table_path = output_dir / table_name
            if not table_path.exists():
                raise FileNotFoundError(f"Missing warehouse table: {table_path}")

            desc_rows = connection.execute(f"DESCRIBE SELECT * FROM '{table_path.as_posix()}'").fetchall()
            actual_cols = {cast(str, row[0]): cast(str, row[1]) for row in desc_rows}
            if "content" in actual_cols or "content_notice" in actual_cols:
                raise AssertionError(f"Metrics-only table {table_name} leaked raw content columns")
            if actual_cols != expected_cols:
                raise AssertionError(f"Schema mismatch in {table_name}: {actual_cols} != {expected_cols}")

            count_row = connection.execute(f"SELECT COUNT(*) FROM '{table_path.as_posix()}'").fetchone()
            assert count_row is not None
            row_counts[table_name] = cast(int, count_row[0])

        snap_bad = connection.execute(
            f"""
            SELECT COUNT(*) FROM '{(output_dir / "snapshots.parquet").as_posix()}'
            WHERE repo_id IS NULL OR snapshot_date IS NULL OR line_count < 0 OR file_count < 1
            """
        ).fetchone()
        assert snap_bad is not None and cast(int, snap_bad[0]) == 0

        fossil_bad = connection.execute(
            f"""
            SELECT COUNT(*) FROM '{(output_dir / "fossils_metadata.parquet").as_posix()}'
            WHERE repo_id IS NULL OR fossil_type NOT IN ('genesis', 'survivor') OR line_number < 1
            """
        ).fetchone()
        assert fossil_bad is not None and cast(int, fossil_bad[0]) == 0

    return row_counts


def build_warehouse(
    output_dir: Path | None = None,
    raw_dir: Path | None = None,
    manifest_path: Path | None = None,
    export_permissive: bool = False,
) -> dict[str, int]:
    """Build and validate all DuckDB-exported Zstd Parquet tables.

    :param output_dir: Target directory for consolidated Parquet files.
    :param raw_dir: Directory containing per-repo JSONL and fossil JSON files.
    :param manifest_path: Path to ``corpus_manifest.json`` for ``repo_id`` and ``spdx_id`` lookup.
    :param export_permissive: When ``True``, also export ``fossils_permissive.parquet`` for allowlisted licenses.
    """
    resolved_output = output_dir or Path("warehouse")
    resolved_raw = raw_dir or (resolved_output / "raw")
    resolved_manifest = manifest_path or (resolved_output / "corpus_manifest.json")

    resolved_output.mkdir(parents=True, exist_ok=True)
    slug_map = load_slug_metadata(resolved_manifest)

    with duckdb.connect() as connection:
        _register_slug_table(connection, slug_map)
        _export_snapshots(connection, resolved_raw, resolved_output)
        _export_activity(connection, resolved_raw, resolved_output)
        _export_dependencies(connection, resolved_raw, resolved_output)
        _export_fossils(connection, resolved_raw, resolved_output, export_permissive)

    row_counts = validate_warehouse(resolved_output)

    ai_commits_dir = resolved_raw / "ai_commits"
    if ai_commits_dir.is_dir() and any(ai_commits_dir.glob("*.jsonl")):
        from scripts import backfill_ai_commits

        ai_rows = backfill_ai_commits.consolidate_ai_commits_parquet(
            ai_commits_dir,
            resolved_output / "ai_commits.parquet",
        )
        row_counts["ai_commits.parquet"] = ai_rows

    return row_counts


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for warehouse construction.

    :param argv: Optional argument list (defaults to ``sys.argv[1:]``).
    """
    parser = argparse.ArgumentParser(description="Build Zstd Parquet warehouse from raw theseus-engine outputs.")
    _ = parser.add_argument("--output-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument("--raw-dir", type=Path, default=None)
    _ = parser.add_argument("--manifest", type=Path, default=None)
    _ = parser.add_argument("--export-permissive", action="store_true")
    return parser.parse_args(argv)


def main() -> int:
    """Run the Parquet warehouse builder CLI."""
    args = parse_args()
    try:
        counts = build_warehouse(
            output_dir=cast(Path, args.output_dir),
            raw_dir=cast(Path | None, args.raw_dir),
            manifest_path=cast(Path | None, args.manifest),
            export_permissive=bool(cast(object, args.export_permissive)),
        )
    except (FileNotFoundError, AssertionError, duckdb.Error) as error:
        print(f"[FAIL] Warehouse build failed: {error}", file=sys.stderr)
        return 1

    summary = ", ".join(f"{name}={count}" for name, count in counts.items())
    print(f"[OK]   Warehouse validated: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

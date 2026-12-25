"""Merge delta Parquet tables from newly blamed repos into the base warehouse."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

import duckdb

WAREHOUSE_TABLES: tuple[str, ...] = (
    "repos_metadata.parquet",
    "snapshots.parquet",
    "snapshot_activity.parquet",
    "dependencies.parquet",
    "fossils_metadata.parquet",
    "fossils_permissive.parquet",
    "ai_commits.parquet",
)


def merge_warehouse_delta(base_dir: Path, delta_dir: Path, out_dir: Path) -> list[str]:
    """Merge ``delta_dir`` Parquet tables into ``base_dir`` tables without touching unrelated rows.

    :param base_dir: Directory containing existing warehouse Parquet tables.
    :param delta_dir: Directory containing delta Parquet tables for newly blamed repos.
    :param out_dir: Destination directory for merged Zstd-compressed Parquet tables.
    :returns: List of merged table filenames written to ``out_dir``.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    with duckdb.connect() as conn:
        for table_name in WAREHOUSE_TABLES:
            base_path = base_dir / table_name
            delta_path = delta_dir / table_name
            out_path = out_dir / table_name

            if base_path.exists() and delta_path.exists():
                _ = conn.execute(
                    f"""
                    COPY (
                        SELECT * FROM '{base_path.as_posix()}'
                        WHERE repo_id NOT IN (
                            SELECT DISTINCT repo_id FROM '{delta_path.as_posix()}' WHERE repo_id IS NOT NULL
                        )
                        UNION ALL
                        SELECT * FROM '{delta_path.as_posix()}'
                    ) TO '{out_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
                    """
                )
                written.append(table_name)
            elif (src := base_path if base_path.exists() else delta_path).exists():
                if src.resolve() != out_path.resolve():
                    _ = shutil.copy2(src, out_path)
                written.append(table_name)

    return written


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for merging warehouse delta tables.

    :param argv: Optional argument list (defaults to ``sys.argv[1:]``).
    """
    parser = argparse.ArgumentParser(description="Merge delta Parquet tables into base warehouse.")
    _ = parser.add_argument("--base-dir", type=Path, required=True)
    _ = parser.add_argument("--delta-dir", type=Path, required=True)
    _ = parser.add_argument("--out-dir", type=Path, required=True)
    return parser.parse_args(argv)


def main() -> int:
    """Run warehouse delta merge CLI."""
    args = parse_args()
    written = merge_warehouse_delta(args.base_dir, args.delta_dir, args.out_dir)
    print(f"[OK]   Merged {len(written)} Parquet table(s) into {args.out_dir}: {', '.join(written)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

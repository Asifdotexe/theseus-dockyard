"""Freeze the current completed corpus manifest into a Git-tracked base sample."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

import duckdb

JsonDict = dict[str, object]

DEFAULT_BASE_SAMPLE_PATH = Path("samples/base_sample.json")


def compute_base_sample_sha256(repo_ids: list[str]) -> str:
    """Compute a deterministic SHA-256 checksum over sorted ``repo_id`` values.

    :param repo_ids: List of canonical repository identifiers.
    """
    payload = "\n".join(sorted(set(repo_ids))).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def load_base_sample_ids(base_sample_path: Path) -> tuple[set[str], JsonDict]:
    """Load canonical ``repo_id`` allowlist and metadata from a base-sample JSON file.

    :param base_sample_path: Path to ``samples/base_sample.json``.
    """
    payload = cast(JsonDict, json.loads(base_sample_path.read_text(encoding="utf-8")))
    raw_repos = payload.get("repos")
    if not isinstance(raw_repos, list):
        raise ValueError(f"Base sample {base_sample_path} missing 'repos' list")

    repo_ids: set[str] = set()
    for raw_item in cast(list[object], raw_repos):
        if not isinstance(raw_item, dict):
            continue
        item = cast(JsonDict, raw_item)
        repo_id = item.get("repo_id")
        if isinstance(repo_id, str) and repo_id:
            repo_ids.add(repo_id)

    return repo_ids, payload


def resolve_base_sample_path(
    raw_value: str | Path | None,
    default_if_exists: bool = False,
) -> Path | None:
    """Resolve an optional ``--base-sample`` CLI value into a Path or ``None``.

    :param raw_value: Raw CLI path/string (``"none"`` disables filtering).
    :param default_if_exists: When ``True`` and ``raw_value`` is ``None``,
        return ``DEFAULT_BASE_SAMPLE_PATH`` if it exists.
    """
    if raw_value is None:
        return DEFAULT_BASE_SAMPLE_PATH if (default_if_exists and DEFAULT_BASE_SAMPLE_PATH.exists()) else None
    text = str(raw_value).strip()
    if not text or text.lower() == "none":
        return None
    return Path(text)


def prepare_filtered_warehouse(
    warehouse_dir: Path,
    base_sample_path: Path,
    dest_dir: Path,
) -> JsonDict:
    """Materialize a temporary warehouse filtered strictly to ``base_sample_path`` ``repo_id`` values.

    :param warehouse_dir: Source warehouse directory.
    :param base_sample_path: Path to ``samples/base_sample.json``.
    :param dest_dir: Destination directory for filtered Parquet tables.
    """
    sample_ids, sample_meta = load_base_sample_ids(base_sample_path)
    dest_dir.mkdir(parents=True, exist_ok=True)
    parquet_names = (
        "repos_metadata.parquet",
        "snapshots.parquet",
        "snapshot_activity.parquet",
        "dependencies.parquet",
        "fossils_metadata.parquet",
    )
    with duckdb.connect() as conn:
        _ = conn.execute("CREATE TEMP TABLE base_sample_ids (repo_id VARCHAR)")
        _ = conn.executemany("INSERT INTO base_sample_ids VALUES (?)", [(rid,) for rid in sorted(sample_ids)])
        for name in parquet_names:
            src = warehouse_dir / name
            if not src.exists():
                continue
            dst = dest_dir / name
            _ = conn.execute(
                f"COPY (SELECT * FROM '{src.as_posix()}' WHERE repo_id IN (SELECT repo_id FROM base_sample_ids)) "
                f"TO '{dst.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
            )
    return {
        "base_sample_id": sample_meta.get("base_sample_id", "base_sample"),
        "base_sample_sha256": sample_meta.get("base_sample_sha256", ""),
        "expected_repos": len(sample_ids),
    }


def freeze_base_sample(
    warehouse_dir: Path | None = None,
    output_path: Path | None = None,
) -> JsonDict:
    """Freeze ``corpus_manifest.json`` into ``samples/base_sample.json``.

    :param warehouse_dir: Directory containing ``corpus_manifest.json`` and ``snapshots.parquet``.
    :param output_path: Destination JSON path (defaults to ``samples/base_sample.json``).
    """
    resolved_dir = warehouse_dir or Path("warehouse")
    manifest_path = resolved_dir / "corpus_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing corpus manifest: {manifest_path}")

    manifest = cast(JsonDict, json.loads(manifest_path.read_text(encoding="utf-8")))
    raw_repos = manifest.get("repos")
    if not isinstance(raw_repos, list):
        raise ValueError(f"Manifest {manifest_path} missing 'repos' list")

    repo_ids: list[str] = []
    for raw_item in cast(list[object], raw_repos):
        if isinstance(raw_item, dict):
            repo_id = cast(JsonDict, raw_item).get("repo_id")
            if isinstance(repo_id, str) and repo_id:
                repo_ids.append(repo_id)

    snapshots_path = resolved_dir / "snapshots.parquet"
    non_empty_snapshot_repos = 0
    if snapshots_path.exists():
        with duckdb.connect() as conn:
            row = conn.execute(
                f"SELECT COUNT(DISTINCT repo_id)::BIGINT FROM '{snapshots_path.as_posix()}'"
            ).fetchone()
            non_empty_snapshot_repos = int(row[0]) if row else 0

    payload: JsonDict = {
        "base_sample_id": "base_sample",
        "frozen_at": datetime.now(timezone.utc).isoformat(),
        "total_repos": len(repo_ids),
        "non_empty_snapshot_repos": non_empty_snapshot_repos,
        "base_sample_sha256": compute_base_sample_sha256(repo_ids),
        "strata_counts": manifest.get("strata_counts", {}),
        "repos": raw_repos,
    }

    target_path = output_path or DEFAULT_BASE_SAMPLE_PATH
    target_path.parent.mkdir(parents=True, exist_ok=True)
    _ = target_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for freezing the base sample.

    :param argv: Optional argument list (defaults to ``sys.argv[1:]``).
    """
    parser = argparse.ArgumentParser(description="Freeze warehouse/corpus_manifest.json into samples/base_sample.json.")
    _ = parser.add_argument("--warehouse-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument("--output", type=Path, default=DEFAULT_BASE_SAMPLE_PATH)
    return parser.parse_args(argv)


def main() -> int:
    """Run the base-sample freeze CLI."""
    args = parse_args()
    try:
        payload = freeze_base_sample(
            warehouse_dir=cast(Path, args.warehouse_dir),
            output_path=cast(Path, args.output),
        )
    except (FileNotFoundError, ValueError, duckdb.Error) as error:
        print(f"[FAIL] Freeze failed: {error}", file=sys.stderr)
        return 1

    print(
        f"[OK]   Froze {payload['total_repos']} repos "
        f"({payload['non_empty_snapshot_repos']} non-empty snapshots) "
        f"to {args.output} (sha256={str(payload['base_sample_sha256'])[:12]})."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

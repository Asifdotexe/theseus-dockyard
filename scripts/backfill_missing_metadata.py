"""One-off script to backfill missing/null ``repos_metadata.parquet`` rows from GitHub GraphQL."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

import duckdb
from dotenv import load_dotenv
from huggingface_hub import hf_hub_download

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import build_corpus, export_observatory_json, ingest_repo_requests, merge_warehouse_delta, publish_dataset

JsonDict = dict[str, object]


def find_repos_missing_metadata(warehouse_dir: Path) -> list[str]:
    """Return sorted ``repo_id`` values present in ``snapshots.parquet`` but missing/null in metadata.

    :param warehouse_dir: Directory containing ``snapshots.parquet`` and ``repos_metadata.parquet``.
    """
    snaps = warehouse_dir / "snapshots.parquet"
    meta = warehouse_dir / "repos_metadata.parquet"
    if not snaps.exists():
        raise FileNotFoundError(f"Missing {snaps}")
    with duckdb.connect() as conn:
        if not meta.exists():
            rows = conn.execute(f"SELECT DISTINCT repo_id FROM '{snaps.as_posix()}' ORDER BY repo_id").fetchall()
        else:
            rows = conn.execute(
                f"""
                SELECT DISTINCT s.repo_id
                FROM '{snaps.as_posix()}' s
                LEFT JOIN '{meta.as_posix()}' m ON s.repo_id = m.repo_id
                WHERE m.repo_id IS NULL
                   OR m.primary_language IS NULL OR m.primary_language = ''
                   OR m.era_cohort IS NULL OR m.era_cohort = ''
                ORDER BY s.repo_id
                """
            ).fetchall()
    return [str(r[0]) for r in rows if r and isinstance(r[0], str) and r[0]]


def backfill_missing_metadata(
    warehouse_dir: Path,
    github_token: str,
    *,
    hf_repo_id: str = "AsifSayyed/theseus-warehouse",
    hf_token: str = "",
    push_hf: bool = False,
) -> tuple[int, int]:
    """Backfill missing/null ``repos_metadata.parquet`` rows and optionally push to Hugging Face.

    :param warehouse_dir: Working warehouse directory.
    :param github_token: GitHub token for batched GraphQL lookups.
    :param hf_repo_id: Hugging Face dataset repository ID.
    :param hf_token: Hugging Face token (required when ``push_hf=True``).
    :param push_hf: When ``True``, re-export Observatory JSONs and push updated tables to HF.
    """
    missing_ids = find_repos_missing_metadata(warehouse_dir)
    if not missing_ids:
        return 0, 0

    collected_at = datetime.now(timezone.utc).isoformat()
    records: list[JsonDict] = []
    skipped = 0
    targets: list[tuple[str, str]] = []
    for rid in missing_ids:
        if "/" in rid:
            owner, name = rid.split("/", 1)
            targets.append((owner, name))

    for offset in range(0, len(targets), ingest_repo_requests.BATCH_SIZE):
        chunk = targets[offset : offset + ingest_repo_requests.BATCH_SIZE]
        query = ingest_repo_requests.build_batched_repo_query(chunk)
        data = ingest_repo_requests._default_graphql_request(github_token, query)
        for idx, (owner, name) in enumerate(chunk):
            raw_node = data.get(f"r{idx}")
            if not isinstance(raw_node, dict):
                print(f"[WARN] {owner}/{name}: not found via GraphQL, skipping.")
                skipped += 1
                continue
            node = cast(JsonDict, raw_node)
            stratum = ingest_repo_requests.assign_stratum(node)
            records.append(build_corpus.normalize_repo_record(node, stratum, collected_at))

    if records:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            base_dir = tmp_path / "base"
            delta_dir = tmp_path / "delta"
            base_dir.mkdir(parents=True, exist_ok=True)
            _ = build_corpus.write_outputs(delta_dir, records, 0, len(records), collected_at)
            meta_src = warehouse_dir / "repos_metadata.parquet"
            if meta_src.exists():
                _ = (base_dir / "repos_metadata.parquet").write_bytes(meta_src.read_bytes())
            _ = merge_warehouse_delta.merge_warehouse_delta(base_dir, delta_dir, warehouse_dir)

    if push_hf and records:
        _ = export_observatory_json.export_observatory_json(warehouse_dir=warehouse_dir)
        _ = publish_dataset.publish_dataset(
            warehouse_dir=warehouse_dir,
            hf_repo_id=hf_repo_id,
            private_hf=False,
            hf_token=hf_token,
            publish_zenodo=False,
            publish_hf=True,
            include_observatory=True,
        )

    return len(records), skipped


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for metadata backfill.

    :param argv: Optional argument list (defaults to ``sys.argv[1:]``).
    """
    parser = argparse.ArgumentParser(description="Backfill missing/null repos_metadata.parquet rows.")
    _ = parser.add_argument("--warehouse-dir", type=Path, default=Path("warehouse/backfill"))
    _ = parser.add_argument("--hf-repo-id", type=str, default="AsifSayyed/theseus-warehouse")
    _ = parser.add_argument("--download-hf", action="store_true", help="Download Parquet tables from HF first.")
    _ = parser.add_argument("--push-hf", action="store_true", help="Export Observatory JSONs and push to HF.")
    return parser.parse_args(argv)


def main() -> int:
    """Run one-off metadata backfill CLI."""
    _ = load_dotenv()
    args = parse_args()
    github_token = os.getenv("GITHUB_TOKEN", "").strip()
    hf_token = os.getenv("HF_TOKEN", "").strip()
    if not github_token:
        print("[FAIL] GITHUB_TOKEN is not set", file=sys.stderr)
        return 1

    wh_dir = cast(Path, args.warehouse_dir)
    wh_dir.mkdir(parents=True, exist_ok=True)
    hf_repo_id = cast(str, args.hf_repo_id)

    if bool(cast(object, args.download_hf)):
        for fname in publish_dataset.REQUIRED_TABLES:
            _ = hf_hub_download(
                repo_id=hf_repo_id,
                filename=fname,
                repo_type="dataset",
                local_dir=str(wh_dir),
                token=hf_token or None,
            )

    updated, skipped = backfill_missing_metadata(
        warehouse_dir=wh_dir,
        github_token=github_token,
        hf_repo_id=hf_repo_id,
        hf_token=hf_token,
        push_hf=bool(cast(object, args.push_hf)),
    )
    print(f"[OK]   Backfilled {updated} repo(s), skipped {skipped}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

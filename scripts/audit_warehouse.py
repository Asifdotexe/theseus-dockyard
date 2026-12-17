"""Audit 300-repo scrape completion rates, failure reasons, and bulk-event spikes."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import duckdb

try:
    from scripts.freeze_base_sample import load_base_sample_ids
except ModuleNotFoundError:
    from freeze_base_sample import load_base_sample_ids

DEFAULT_MIN_COMPLETION_RATE = 0.95


@dataclass(frozen=True)
class BaseSampleAudit:
    """Completeness and attrition metrics for a fixed ``base_sample.json``."""

    base_sample_id: str
    base_sample_sha256: str
    expected_repos: int
    completed_repos: int
    failed_repos: int
    missing_repos: int
    snapshot_repos: int
    attrition_repos: list[str]


@dataclass(frozen=True)
class AuditSummary:
    """Structured results from auditing ``runs.db`` and consolidated Parquet tables."""

    total_repos: int
    completed_repos: int
    failed_repos: int
    completion_rate: float
    passed_gate: bool
    failures: list[tuple[str, str, float, str]]
    bulk_spikes: list[tuple[str, str, int, int]]
    category_lines: list[tuple[str, int]]
    top_packages: list[tuple[str, str, int]]
    fossil_rows: int
    base_sample: BaseSampleAudit | None = None


def classify_error_reason(error_msg: str) -> str:
    """Group a raw worker error string into a concise failure category.

    :param error_msg: Error message recorded in ``warehouse/runs.db``.
    """
    lower = error_msg.lower()
    if "timed out" in lower:
        return "timeout"
    if "git clone" in lower or "could not resolve" in lower or "repository not found" in lower:
        return "clone_error"
    return "engine_error"


def merge_shard_dbs(shard_dbs: list[Path], target_db: Path) -> None:
    """Merge multiple sharded ``runs.db`` SQLite databases into one consolidated DB.

    :param shard_dbs: List of shard ``runs.db`` paths.
    :param target_db: Destination consolidated ``runs.db`` path.
    """
    target_db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(target_db) as dst_conn:
        _ = dst_conn.execute(
            """
            CREATE TABLE IF NOT EXISTS repo_runs (
                repo_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                duration_sec REAL,
                error_msg TEXT,
                last_snapshot TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )
        for shard_db in shard_dbs:
            if not shard_db.exists():
                continue
            with sqlite3.connect(shard_db) as src_conn:
                rows = cast(
                    list[tuple[str, str, float | None, str | None, str | None, str]],
                    src_conn.execute(
                        "SELECT repo_id, status, duration_sec, error_msg, last_snapshot, updated_at FROM repo_runs"
                    ).fetchall(),
                )
            status_rank_new = (
                "CASE excluded.status "
                "WHEN 'completed' THEN 3 "
                "WHEN 'failed' THEN 2 "
                "WHEN 'running' THEN 1 "
                "WHEN 'cloning' THEN 1 "
                "ELSE 0 END"
            )
            status_rank_old = (
                "CASE repo_runs.status "
                "WHEN 'completed' THEN 3 "
                "WHEN 'failed' THEN 2 "
                "WHEN 'running' THEN 1 "
                "WHEN 'cloning' THEN 1 "
                "ELSE 0 END"
            )
            _ = dst_conn.executemany(
                f"""
                INSERT INTO repo_runs VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(repo_id) DO UPDATE SET
                    status = excluded.status,
                    duration_sec = excluded.duration_sec,
                    error_msg = excluded.error_msg,
                    last_snapshot = excluded.last_snapshot,
                    updated_at = excluded.updated_at
                WHERE ({status_rank_new}) > ({status_rank_old})
                   OR (({status_rank_new}) = ({status_rank_old}) AND excluded.updated_at >= repo_runs.updated_at)
                """,
                rows,
            )


def run_audit(
    warehouse_dir: Path | None = None,
    min_completion_rate: float = DEFAULT_MIN_COMPLETION_RATE,
    base_sample_path: Path | None = None,
) -> AuditSummary:
    """Audit ``runs.db`` and Parquet warehouse tables and return an ``AuditSummary``.

    :param warehouse_dir: Warehouse directory containing ``runs.db`` and Parquet files.
    :param min_completion_rate: Minimum required completion ratio (default ``0.95``).
    :param base_sample_path: Optional path to ``samples/base_sample.json`` for attrition auditing.
    """
    resolved_dir = warehouse_dir or Path("warehouse")
    db_path = resolved_dir / "runs.db"
    if not db_path.exists():
        raise FileNotFoundError(f"Checkpoint database not found: {db_path}")

    with sqlite3.connect(db_path) as conn:
        status_rows = cast(
            list[tuple[str, int]],
            conn.execute("SELECT status, COUNT(*) FROM repo_runs GROUP BY status").fetchall(),
        )
        failed_rows = cast(
            list[tuple[str, float | None, str | None]],
            conn.execute(
                "SELECT repo_id, duration_sec, error_msg FROM repo_runs WHERE status = 'failed' ORDER BY repo_id"
            ).fetchall(),
        )
        run_status_map = {
            cast(str, row[0]): cast(str, row[1])
            for row in conn.execute("SELECT repo_id, status FROM repo_runs").fetchall()
        }

    counts_by_status = dict(status_rows)
    total_repos = sum(counts_by_status.values())
    completed_repos = counts_by_status.get("completed", 0)
    failed_repos = counts_by_status.get("failed", 0)
    completion_rate = (completed_repos / total_repos) if total_repos > 0 else 0.0
    passed_gate = total_repos > 0 and completion_rate >= min_completion_rate

    failures = [
        (
            repo_id,
            classify_error_reason(error_msg or ""),
            float(duration_sec or 0.0),
            error_msg or "",
        )
        for repo_id, duration_sec, error_msg in failed_rows
    ]

    bulk_spikes: list[tuple[str, str, int, int]] = []
    category_lines: list[tuple[str, int]] = []
    top_packages: list[tuple[str, str, int]] = []
    fossil_rows = 0

    with duckdb.connect() as duck:
        act_path = resolved_dir / "snapshot_activity.parquet"
        if act_path.exists():
            raw_spikes = duck.execute(
                f"""
                SELECT repo_id, snapshot_date, max_single_commit_files, commits_in_month
                FROM '{act_path.as_posix()}'
                WHERE is_bulk_event_suspected = TRUE
                ORDER BY max_single_commit_files DESC, repo_id
                LIMIT 20
                """
            ).fetchall()
            bulk_spikes = [(cast(str, r[0]), cast(str, r[1]), cast(int, r[2]), cast(int, r[3])) for r in raw_spikes]

        snap_path = resolved_dir / "snapshots.parquet"
        if snap_path.exists():
            raw_cats = duck.execute(
                f"""
                SELECT file_category, SUM(line_count)::BIGINT AS total_lines
                FROM '{snap_path.as_posix()}'
                GROUP BY file_category
                ORDER BY total_lines DESC
                """
            ).fetchall()
            category_lines = [(cast(str, r[0]), cast(int, r[1])) for r in raw_cats]

        deps_path = resolved_dir / "dependencies.parquet"
        if deps_path.exists():
            raw_pkgs = duck.execute(
                f"""
                SELECT ecosystem, package, COUNT(DISTINCT repo_id)::BIGINT AS repo_count
                FROM '{deps_path.as_posix()}'
                GROUP BY ecosystem, package
                ORDER BY repo_count DESC, ecosystem, package
                LIMIT 15
                """
            ).fetchall()
            top_packages = [(cast(str, r[0]), cast(str, r[1]), cast(int, r[2])) for r in raw_pkgs]

        fossils_path = resolved_dir / "fossils_metadata.parquet"
        if fossils_path.exists():
            f_row = duck.execute(f"SELECT COUNT(*) FROM '{fossils_path.as_posix()}'").fetchone()
            fossil_rows = cast(int, f_row[0]) if f_row else 0

    base_sample_audit: BaseSampleAudit | None = None
    if base_sample_path is not None:
        sample_ids, sample_meta = load_base_sample_ids(base_sample_path)
        sample_completed = sum(1 for rid in sample_ids if run_status_map.get(rid) == "completed")
        sample_failed = sum(1 for rid in sample_ids if run_status_map.get(rid) == "failed")
        attrition = sorted(rid for rid in sample_ids if rid not in run_status_map)
        sample_snap_repos = 0
        snap_path = resolved_dir / "snapshots.parquet"
        if snap_path.exists() and sample_ids:
            with duckdb.connect() as duck:
                _ = duck.execute("CREATE TEMP TABLE bs_ids (repo_id VARCHAR)")
                _ = duck.executemany("INSERT INTO bs_ids VALUES (?)", [(rid,) for rid in sorted(sample_ids)])
                row = duck.execute(
                    f"SELECT COUNT(DISTINCT repo_id)::BIGINT FROM '{snap_path.as_posix()}' "
                    "WHERE repo_id IN (SELECT repo_id FROM bs_ids)"
                ).fetchone()
                sample_snap_repos = int(row[0]) if row else 0
        base_sample_audit = BaseSampleAudit(
            base_sample_id=str(sample_meta.get("base_sample_id", "base_sample")),
            base_sample_sha256=str(sample_meta.get("base_sample_sha256", "")),
            expected_repos=len(sample_ids),
            completed_repos=sample_completed,
            failed_repos=sample_failed,
            missing_repos=len(attrition),
            snapshot_repos=sample_snap_repos,
            attrition_repos=attrition,
        )

    return AuditSummary(
        total_repos=total_repos,
        completed_repos=completed_repos,
        failed_repos=failed_repos,
        completion_rate=completion_rate,
        passed_gate=passed_gate,
        failures=failures,
        bulk_spikes=bulk_spikes,
        category_lines=category_lines,
        top_packages=top_packages,
        fossil_rows=fossil_rows,
        base_sample=base_sample_audit,
    )


def format_markdown_report(summary: AuditSummary) -> str:
    """Format an ``AuditSummary`` as a concise Markdown report.

    :param summary: Audit summary returned by ``run_audit``.
    """
    gate_label = "PASS" if summary.passed_gate else "FAIL"
    completion_str = f"{summary.completed_repos}/{summary.total_repos} = {summary.completion_rate:.1%}"
    lines = [
        "# Corpus Scrape & Data Quality Audit",
        "",
        f"- Gate (`>= 95%` completed): **{gate_label}** ({completion_str})",
        f"- Failed repos: {summary.failed_repos}",
        f"- Fossil metadata rows: {summary.fossil_rows}",
        "",
        "## Failure Breakdown",
    ]
    if not summary.failures:
        lines.append("No failed repositories.")
    else:
        lines.append("| Repo | Category | Duration (s) | Reason |")
        lines.append("| :--- | :--- | ---: | :--- |")
        for repo_id, cat, dur, msg in summary.failures:
            clean_msg = msg.replace("|", "/").replace("\n", " ")[:120]
            lines.append(f"| `{repo_id}` | `{cat}` | {dur:.1f} | {clean_msg} |")

    lines.extend(["", "## Top Bulk-Event Spikes (`is_bulk_event_suspected = TRUE`)"])
    if not summary.bulk_spikes:
        lines.append("No bulk events flagged.")
    else:
        lines.append("| Repo | Month | Max Single-Commit Files | Commits in Month |")
        lines.append("| :--- | :--- | ---: | ---: |")
        for repo_id, month, max_files, commits in summary.bulk_spikes:
            lines.append(f"| `{repo_id}` | `{month}` | {max_files} | {commits} |")

    lines.extend(["", "## Line Counts by File Category"])
    if not summary.category_lines:
        lines.append("No snapshot rows found.")
    else:
        lines.append("| Category | Total Lines |")
        lines.append("| :--- | ---: |")
        for cat, total in summary.category_lines:
            lines.append(f"| `{cat}` | {total:,} |")

    if summary.base_sample is not None:
        bs = summary.base_sample
        lines.extend(
            [
                "",
                "## Base Sample Integrity",
                f"- Sample ID: `{bs.base_sample_id}` (`sha256={bs.base_sample_sha256[:12]}`)",
                f"- Expected repos: {bs.expected_repos} | Completed in runs.db: {bs.completed_repos} | "
                f"Failed: {bs.failed_repos} | Missing (`base_sample_attrition`): {bs.missing_repos}",
                f"- Non-empty snapshot repos: {bs.snapshot_repos}",
            ]
        )
        if bs.attrition_repos:
            preview = ", ".join(f"`{r}`" for r in bs.attrition_repos[:10])
            lines.append(f"- Attrition sample: {preview}")

    return "\n".join(lines) + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the warehouse data quality audit.

    :param argv: Optional argument list (defaults to ``sys.argv[1:]``).
    """
    parser = argparse.ArgumentParser(description="Audit scrape completion rates, failures, and bulk spikes.")
    _ = parser.add_argument("--warehouse-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument("--min-rate", type=float, default=DEFAULT_MIN_COMPLETION_RATE)
    _ = parser.add_argument("--report-out", type=Path, default=None)
    _ = parser.add_argument("--allow-partial", action="store_true")
    _ = parser.add_argument("--base-sample", type=Path, default=None)
    return parser.parse_args(argv)


def main() -> int:
    """Run the data quality audit CLI."""
    args = parse_args()
    try:
        summary = run_audit(
            warehouse_dir=cast(Path, args.warehouse_dir),
            min_completion_rate=cast(float, args.min_rate),
            base_sample_path=cast(Path | None, args.base_sample),
        )
    except (FileNotFoundError, duckdb.Error) as error:
        print(f"[FAIL] Audit failed: {error}", file=sys.stderr)
        return 1

    report_md = format_markdown_report(summary)
    report_out = cast(Path | None, args.report_out)
    if report_out is not None:
        report_out.parent.mkdir(parents=True, exist_ok=True)
        _ = report_out.write_text(report_md, encoding="utf-8")

    tag = "OK" if summary.passed_gate else "FAIL"
    comp = f"{summary.completed_repos}/{summary.total_repos} ({summary.completion_rate:.1%})"
    print(f"[{tag}] Completion: {comp}, bulk spikes: {len(summary.bulk_spikes)}")
    if summary.passed_gate or bool(cast(object, args.allow_partial)):
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())

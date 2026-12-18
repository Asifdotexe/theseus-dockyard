"""Generate the recurring Dec 31 'The Theseus Index Wrapped' report and SWD charts."""
# pyright: reportUnknownMemberType=false

from __future__ import annotations

import argparse
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

import duckdb
import matplotlib
from matplotlib import pyplot as plt

matplotlib.use("Agg")

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import evaluate_hypotheses, freeze_base_sample, generate_quarterly_report, report_banner

JsonDict = dict[str, object]

SIZE_TIER_ORDER: tuple[str, ...] = (
    "Small (<10k lines)",
    "Medium (10k-100k)",
    "Large (100k-1M)",
    "Monorepo (>1M)",
)
MONTH_NAMES: tuple[str, ...] = ("Dec", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov")


def _as_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text and (text.isdigit() or (text[0] in "+-" and text[1:].isdigit())):
            return int(text)
    return default


def _as_float(value: object, default: float = 0.0) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def compute_horizon_windows(year: int) -> tuple[tuple[str, str], tuple[str, str]]:
    """Return equal 12-month ``(Sample A, Sample B)`` inclusive ``YYYY-MM`` ranges.

    Excludes partial ``YYYY-12`` of ``year`` so both horizons span 12 complete months
    (``Dec .. Nov``).
    """
    sample_a = (f"{year - 2:04d}-12", f"{year - 1:04d}-11")
    sample_b = (f"{year - 1:04d}-12", f"{year:04d}-11")
    return sample_a, sample_b


def _month_list(start_ym: str, end_ym: str) -> list[str]:
    sy, sm = int(start_ym[:4]), int(start_ym[5:7])
    ey, em = int(end_ym[:4]), int(end_ym[5:7])
    months: list[str] = []
    cur = sy * 12 + (sm - 1)
    end = ey * 12 + (em - 1)
    while cur <= end:
        months.append(f"{cur // 12:04d}-{(cur % 12) + 1:02d}")
        cur += 1
    return months


def _fetch_wrapped_metrics(warehouse_dir: Path, year: int) -> JsonDict:
    snapshots_path = warehouse_dir / "snapshots.parquet"
    activity_path = warehouse_dir / "snapshot_activity.parquet"
    deps_path = warehouse_dir / "dependencies.parquet"
    if not snapshots_path.exists():
        raise FileNotFoundError(f"Missing required Parquet table: {snapshots_path}")

    (a_start, a_end), (b_start, b_end) = compute_horizon_windows(year)
    a_months = _month_list(a_start, a_end)
    b_months = _month_list(b_start, b_end)
    snap_posix = snapshots_path.as_posix()

    with duckdb.connect() as conn:
        # Matched repos present in both Sample A and Sample B (strictly <= b_end, excluding year-12)
        matched_rows = cast(
            list[tuple[object, ...]],
            conn.execute(
                f"""
                WITH in_a AS (
                    SELECT DISTINCT repo_id FROM '{snap_posix}'
                    WHERE snapshot_date BETWEEN '{a_start}' AND '{a_end}'
                ),
                in_b AS (
                    SELECT DISTINCT repo_id FROM '{snap_posix}'
                    WHERE snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                )
                SELECT a.repo_id FROM in_a a JOIN in_b b ON a.repo_id = b.repo_id
                """
            ).fetchall(),
        )
        matched_repos = {_as_str(r[0]) for r in matched_rows}

        # 1. Language growth / removal across matched repos (end of Sample A vs end of Sample B)
        lang_rows = cast(
            list[tuple[object, ...]],
            conn.execute(
                f"""
                WITH matched AS (
                    SELECT DISTINCT s1.repo_id
                    FROM '{snap_posix}' s1
                    JOIN '{snap_posix}' s2 ON s1.repo_id = s2.repo_id
                    WHERE s1.snapshot_date BETWEEN '{a_start}' AND '{a_end}'
                      AND s2.snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                ),
                end_a AS (
                    SELECT s.repo_id, MAX(s.snapshot_date) AS dt
                    FROM '{snap_posix}' s JOIN matched m ON s.repo_id = m.repo_id
                    WHERE s.snapshot_date BETWEEN '{a_start}' AND '{a_end}'
                    GROUP BY s.repo_id
                ),
                end_b AS (
                    SELECT s.repo_id, MAX(s.snapshot_date) AS dt
                    FROM '{snap_posix}' s JOIN matched m ON s.repo_id = m.repo_id
                    WHERE s.snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                    GROUP BY s.repo_id
                ),
                la AS (
                    SELECT s.language, SUM(s.line_count)::BIGINT AS lines_a
                    FROM '{snap_posix}' s JOIN end_a ea ON s.repo_id = ea.repo_id AND s.snapshot_date = ea.dt
                    WHERE s.file_category = 'source'
                    GROUP BY s.language
                ),
                lb AS (
                    SELECT s.language, SUM(s.line_count)::BIGINT AS lines_b
                    FROM '{snap_posix}' s JOIN end_b eb ON s.repo_id = eb.repo_id AND s.snapshot_date = eb.dt
                    WHERE s.file_category = 'source'
                    GROUP BY s.language
                )
                SELECT
                    COALESCE(la.language, lb.language) AS language,
                    COALESCE(la.lines_a, 0)::BIGINT AS lines_a,
                    COALESCE(lb.lines_b, 0)::BIGINT AS lines_b,
                    (COALESCE(lb.lines_b, 0) - COALESCE(la.lines_a, 0))::BIGINT AS net_delta
                FROM la FULL OUTER JOIN lb ON la.language = lb.language
                ORDER BY net_delta DESC
                """
            ).fetchall(),
        )
        total_a = sum(_as_int(r[1]) for r in lang_rows if _as_str(r[0]) not in {"", "other", "lockfile"})
        total_b = sum(_as_int(r[2]) for r in lang_rows if _as_str(r[0]) not in {"", "other", "lockfile"})
        languages_yoy: list[JsonDict] = []
        for r in lang_rows:
            raw_lang = _as_str(r[0])
            if raw_lang in {"", "other", "lockfile"}:
                continue
            la = _as_int(r[1])
            lb = _as_int(r[2])
            pct_a = (100.0 * la / total_a) if total_a > 0 else 0.0
            pct_b = (100.0 * lb / total_b) if total_b > 0 else 0.0
            languages_yoy.append(
                {
                    "language": generate_quarterly_report.format_lang_label(raw_lang),
                    "raw_language": raw_lang,
                    "lines_a": la,
                    "lines_b": lb,
                    "net_delta": _as_int(r[3]),
                    "share_a_pct": round(pct_a, 2),
                    "share_b_pct": round(pct_b, 2),
                    "share_delta_pp": round(pct_b - pct_a, 2),
                }
            )
        languages_yoy.sort(key=lambda item: _as_float(item["share_delta_pp"]), reverse=True)

        # 2. Top 3 packages per ecosystem (Sample B) + fastest risers (Sample A -> Sample B)
        top_packages: list[JsonDict] = []
        package_movers: list[JsonDict] = []
        if deps_path.exists():
            dep_posix = deps_path.as_posix()
            pkg_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    WITH counts AS (
                        SELECT ecosystem, package, COUNT(DISTINCT repo_id)::INTEGER AS repos_b
                        FROM '{dep_posix}'
                        WHERE snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                          AND ecosystem IN ('pypi', 'npm', 'cargo', 'go')
                        GROUP BY ecosystem, package
                    ),
                    ranked AS (
                        SELECT
                            ecosystem,
                            package,
                            repos_b,
                            ROW_NUMBER() OVER (PARTITION BY ecosystem ORDER BY repos_b DESC, package ASC) AS rn
                        FROM counts
                    )
                    SELECT ecosystem, package, repos_b FROM ranked WHERE rn <= 3
                    ORDER BY ecosystem, repos_b DESC
                    """
                ).fetchall(),
            )
            top_packages = [
                {"ecosystem": _as_str(r[0]), "package": _as_str(r[1]), "repos_b": _as_int(r[2])} for r in pkg_rows
            ]

            mover_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    WITH a_pkgs AS (
                        SELECT ecosystem, package, COUNT(DISTINCT repo_id)::INTEGER AS repos_a
                        FROM '{dep_posix}'
                        WHERE snapshot_date BETWEEN '{a_start}' AND '{a_end}'
                        GROUP BY ecosystem, package
                    ),
                    b_pkgs AS (
                        SELECT ecosystem, package, COUNT(DISTINCT repo_id)::INTEGER AS repos_b
                        FROM '{dep_posix}'
                        WHERE snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                        GROUP BY ecosystem, package
                    )
                    SELECT
                        b.ecosystem,
                        b.package,
                        COALESCE(a.repos_a, 0) AS repos_a,
                        b.repos_b,
                        (b.repos_b - COALESCE(a.repos_a, 0)) AS delta
                    FROM b_pkgs b
                    LEFT JOIN a_pkgs a ON b.ecosystem = a.ecosystem AND b.package = a.package
                    ORDER BY delta DESC, b.repos_b DESC
                    LIMIT 5
                    """
                ).fetchall(),
            )
            package_movers = [
                {
                    "ecosystem": _as_str(r[0]),
                    "package": _as_str(r[1]),
                    "repos_a": _as_int(r[2]),
                    "repos_b": _as_int(r[3]),
                    "delta": _as_int(r[4]),
                }
                for r in mover_rows
            ]

        # 3. Bot vs Human commit ratio across the 12 months (Sample A vs Sample B overlay)
        bot_a: list[float] = []
        bot_b: list[float] = []
        theseus_abs: list[JsonDict] = []
        theseus_rel: list[JsonDict] = []
        if activity_path.exists():
            act_posix = activity_path.as_posix()
            act_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        snapshot_date,
                        ROUND(100.0 * SUM(bot_commits_in_month) / NULLIF(SUM(commits_in_month), 0), 3) AS bot_pct
                    FROM '{act_posix}'
                    WHERE snapshot_date BETWEEN '{a_start}' AND '{b_end}'
                    GROUP BY snapshot_date
                    ORDER BY snapshot_date
                    """
                ).fetchall(),
            )
            bot_by_ym = {_as_str(r[0]): _as_float(r[1]) for r in act_rows}
            bot_a = [bot_by_ym.get(ym, 0.0) for ym in a_months]
            bot_b = [bot_by_ym.get(ym, 0.0) for ym in b_months]

            abs_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        repo_id,
                        SUM(commits_in_month)::BIGINT AS commits,
                        SUM(lines_added_in_month + lines_deleted_in_month)::BIGINT AS total_churn
                    FROM '{act_posix}'
                    WHERE snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                      AND is_bulk_event_suspected = FALSE
                    GROUP BY repo_id
                    ORDER BY total_churn DESC
                    LIMIT 5
                    """
                ).fetchall(),
            )
            theseus_abs = [
                {"repo_id": _as_str(r[0]), "commits": _as_int(r[1]), "total_churn": _as_int(r[2])} for r in abs_rows
            ]

            rel_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    WITH start_sizes AS (
                        SELECT repo_id, SUM(line_count)::BIGINT AS start_lines
                        FROM '{snap_posix}'
                        WHERE snapshot_date = (
                            SELECT MIN(snapshot_date) FROM '{snap_posix}'
                            WHERE snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                        )
                          AND file_category = 'source'
                        GROUP BY repo_id
                        HAVING SUM(line_count) >= 1000
                    ),
                    churn_b AS (
                        SELECT
                            repo_id,
                            SUM(lines_added_in_month + lines_deleted_in_month)::BIGINT AS total_churn
                        FROM '{act_posix}'
                        WHERE snapshot_date BETWEEN '{b_start}' AND '{b_end}'
                          AND is_bulk_event_suspected = FALSE
                        GROUP BY repo_id
                    )
                    SELECT
                        c.repo_id,
                        s.start_lines,
                        c.total_churn,
                        ROUND(100.0 * c.total_churn / s.start_lines, 1) AS turnover_pct
                    FROM churn_b c
                    JOIN start_sizes s ON c.repo_id = s.repo_id
                    ORDER BY turnover_pct DESC
                    LIMIT 5
                    """
                ).fetchall(),
            )
            theseus_rel = [
                {
                    "repo_id": _as_str(r[0]),
                    "start_lines": _as_int(r[1]),
                    "total_churn": _as_int(r[2]),
                    "turnover_pct": _as_float(r[3]),
                }
                for r in rel_rows
            ]

        # 4. 12-month retention by codebase size tier (Sample A vs Sample B)
        tier_case = (
            "CASE "
            "WHEN start_lines < 10000 THEN 'Small (<10k lines)' "
            "WHEN start_lines < 100000 THEN 'Medium (10k-100k)' "
            "WHEN start_lines < 1000000 THEN 'Large (100k-1M)' "
            "ELSE 'Monorepo (>1M)' END"
        )

        def _retention_for_window(w_start: str, w_end: str, cutoff_author_yr: int) -> dict[str, float]:
            rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    WITH repo_bounds AS (
                        SELECT
                            repo_id,
                            MIN(snapshot_date) AS first_dt,
                            MAX(snapshot_date) AS last_dt
                        FROM '{snap_posix}'
                        WHERE snapshot_date BETWEEN '{w_start}' AND '{w_end}'
                          AND file_category = 'source'
                        GROUP BY repo_id
                        HAVING MIN(snapshot_date) < MAX(snapshot_date)
                    ),
                    start_totals AS (
                        SELECT
                            s.repo_id,
                            SUM(s.line_count)::DOUBLE AS start_lines
                        FROM '{snap_posix}' s
                        JOIN repo_bounds b ON s.repo_id = b.repo_id AND s.snapshot_date = b.first_dt
                        WHERE s.file_category = 'source'
                        GROUP BY s.repo_id
                        HAVING SUM(s.line_count) > 0
                    ),
                    end_kept AS (
                        SELECT
                            s.repo_id,
                            SUM(s.line_count)::DOUBLE AS kept_lines
                        FROM '{snap_posix}' s
                        JOIN repo_bounds b ON s.repo_id = b.repo_id AND s.snapshot_date = b.last_dt
                        WHERE s.file_category = 'source'
                          AND s.author_year <= {cutoff_author_yr}
                        GROUP BY s.repo_id
                    )
                    SELECT
                        {tier_case} AS size_tier,
                        ROUND(
                            100.0 * LEAST(1.0, SUM(COALESCE(e.kept_lines, 0.0)) / NULLIF(SUM(st.start_lines), 0)),
                            2
                        ) AS retention_pct
                    FROM start_totals st
                    LEFT JOIN end_kept e ON st.repo_id = e.repo_id
                    GROUP BY size_tier
                    """
                ).fetchall(),
            )
            return {_as_str(r[0]): _as_float(r[1]) for r in rows}

        ret_a = _retention_for_window(a_start, a_end, year - 2)
        ret_b = _retention_for_window(b_start, b_end, year - 1)

        # 5. Head-to-head stack migrations & dependency bloat (Queries 10 & 11)
        stack_migrations: list[JsonDict] = []
        dependency_bloat: list[JsonDict] = []
        if deps_path.exists():
            mig_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        CAST(substr(snapshot_date, 1, 4) AS INTEGER) AS snap_year,
                        COUNT(DISTINCT CASE WHEN package = 'pandas' THEN repo_id END)::BIGINT AS pandas_repos,
                        COUNT(DISTINCT CASE WHEN package = 'polars' THEN repo_id END)::BIGINT AS polars_repos,
                        COUNT(DISTINCT CASE WHEN package = 'black' THEN repo_id END)::BIGINT AS black_repos,
                        COUNT(DISTINCT CASE WHEN package = 'ruff' THEN repo_id END)::BIGINT AS ruff_repos,
                        COUNT(DISTINCT CASE WHEN package = 'requests' THEN repo_id END)::BIGINT AS requests_repos,
                        COUNT(DISTINCT CASE WHEN package = 'httpx' THEN repo_id END)::BIGINT AS httpx_repos,
                        COUNT(DISTINCT CASE WHEN package = 'moment' THEN repo_id END)::BIGINT AS moment_repos,
                        COUNT(DISTINCT CASE WHEN package = 'dayjs' THEN repo_id END)::BIGINT AS dayjs_repos
                    FROM '{deps_path.as_posix()}'
                    WHERE CAST(substr(snapshot_date, 1, 4) AS INTEGER) <= {year}
                    GROUP BY 1
                    ORDER BY 1
                    """
                ).fetchall(),
            )
            for r in mig_rows:
                stack_migrations.append(
                    {
                        "snap_year": _as_int(r[0]),
                        "pandas": _as_int(r[1]),
                        "polars": _as_int(r[2]),
                        "black": _as_int(r[3]),
                        "ruff": _as_int(r[4]),
                        "requests": _as_int(r[5]),
                        "httpx": _as_int(r[6]),
                        "moment": _as_int(r[7]),
                        "dayjs": _as_int(r[8]),
                    }
                )

            bloat_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    WITH per_repo_year AS (
                        SELECT
                            CAST(substr(snapshot_date, 1, 4) AS INTEGER) AS snap_year,
                            repo_id,
                            COUNT(DISTINCT package)::DOUBLE AS unique_packages
                        FROM '{deps_path.as_posix()}'
                        WHERE CAST(substr(snapshot_date, 1, 4) AS INTEGER) <= {year}
                        GROUP BY 1, 2
                    )
                    SELECT
                        snap_year,
                        COUNT(*)::BIGINT AS repos_with_manifests,
                        ROUND(AVG(unique_packages), 1) AS avg_packages_per_repo,
                        ROUND(MEDIAN(unique_packages), 1) AS median_packages_per_repo
                    FROM per_repo_year
                    GROUP BY 1
                    ORDER BY 1
                    """
                ).fetchall(),
            )
            for r in bloat_rows:
                dependency_bloat.append(
                    {
                        "snap_year": _as_int(r[0]),
                        "repos_with_manifests": _as_int(r[1]),
                        "avg_packages_per_repo": _as_float(r[2]),
                        "median_packages_per_repo": _as_float(r[3]),
                    }
                )

    return {
        "year": year,
        "a_range": (a_start, a_end),
        "b_range": (b_start, b_end),
        "matched_repo_count": len(matched_repos),
        "languages_yoy": languages_yoy,
        "top_packages": top_packages,
        "package_movers": package_movers,
        "bot_a": bot_a,
        "bot_b": bot_b,
        "ret_a": ret_a,
        "ret_b": ret_b,
        "theseus_abs": theseus_abs,
        "theseus_rel": theseus_rel,
        "stack_migrations": stack_migrations,
        "dependency_bloat": dependency_bloat,
    }


def _render_languages_chart(languages_yoy: list[JsonDict], year: int, out_stem: Path) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    gainers = [item for item in languages_yoy if _as_float(item["share_delta_pp"]) > 0][:3]
    losers = sorted(
        [item for item in languages_yoy if _as_float(item["share_delta_pp"]) < 0],
        key=lambda item: _as_float(item["share_delta_pp"]),
    )[:3]
    combined = list(reversed(losers)) + list(reversed(gainers))

    fig = plt.figure(figsize=(8.8, 4.6))
    ax = fig.add_subplot(111)
    _ = ax.grid(False)
    _ = ax.spines["bottom"].set_visible(False)
    _ = ax.set_xticks([])

    if combined:
        labels = [_as_str(item["language"]) for item in combined]
        vals = [_as_float(item["share_delta_pp"]) for item in combined]
        colors = ["#2563EB" if v >= 0 else "#D94E34" for v in vals]
        _ = ax.barh(labels, vals, color=colors, height=0.62)
        _ = ax.axvline(0.0, color="#9CA3AF", linewidth=0.9)
        max_abs = max((abs(v) for v in vals), default=1.0)
        _ = ax.set_xlim(-max_abs * 1.32, max_abs * 1.32)
        for idx, val in enumerate(vals):
            ha = "left" if val >= 0 else "right"
            offset = max_abs * 0.03 if val >= 0 else -max_abs * 0.03
            _ = ax.text(
                val + offset,
                idx,
                f"{val:+.2f} pp",
                va="center",
                ha=ha,
                fontsize=8.8,
                fontweight="bold",
                color=colors[idx],
            )
        top_lang = _as_str(gainers[0]["language"]) if gainers else "Top languages"
        title = f"{top_lang} gained the most share while legacy stacks declined ({year} Wrapped)"
    else:
        _ = ax.text(0.5, 0.5, "Insufficient matched language snapshots", ha="center", va="center")
        title = f"Language Share Shift ({year} Wrapped)"

    _ = ax.set_title(title, loc="left", fontsize=12.5, fontweight="bold", color="#111827", pad=24)
    _ = ax.text(
        0.0,
        1.02,
        f"Change in share of total source lines (percentage points): {year - 1} vs. {year}",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=9.0,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(ax, f"{year} Wrapped")
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def _render_packages_chart(top_packages: list[JsonDict], year: int, out_stem: Path) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    fig = plt.figure(figsize=(8.8, 5.0))
    ax = fig.add_subplot(111)
    _ = ax.grid(False)
    _ = ax.spines["bottom"].set_visible(False)
    _ = ax.set_xticks([])

    eco_max: dict[str, int] = {}
    for row in top_packages:
        eco = _as_str(row["ecosystem"])
        eco_max[eco] = max(eco_max.get(eco, 0), _as_int(row["repos_b"]))
    sorted_packages = sorted(
        top_packages,
        key=lambda r: (-eco_max.get(_as_str(r["ecosystem"]), 0), _as_str(r["ecosystem"]), -_as_int(r["repos_b"])),
    )
    items = list(reversed(sorted_packages))
    if items:
        labels = [f"{_as_str(r['ecosystem'])}: {_as_str(r['package'])}" for r in items]
        vals = [_as_int(r["repos_b"]) for r in items]
        eco_palette = {"pypi": "#2563EB", "npm": "#D94E34", "cargo": "#059669", "go": "#7C3AED"}
        colors = [eco_palette.get(_as_str(r["ecosystem"]), "#6B7280") for r in items]
        _ = ax.barh(labels, vals, color=colors, height=0.66)
        max_v = max(vals) if vals else 1
        _ = ax.set_xlim(0, max_v * 1.2)
        for idx, val in enumerate(vals):
            _ = ax.text(
                val + max_v * 0.02,
                idx,
                f"{val} repos",
                va="center",
                ha="left",
                fontsize=8.6,
                fontweight="bold",
                color=colors[idx],
            )
    else:
        _ = ax.text(0.5, 0.5, "No dependency manifest records in Sample B", ha="center", va="center")

    _ = ax.set_title(
        f"Top 3 packages per ecosystem ({year} Wrapped)",
        loc="left",
        fontsize=12.0,
        fontweight="bold",
        color="#111827",
        pad=24,
    )
    _ = ax.text(
        0.0,
        1.02,
        f"Unique repositories declaring each package during Dec {year - 1}-Nov {year}",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=9.0,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(ax, f"{year} Wrapped")
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def _render_bot_ratio_chart(bot_a: list[float], bot_b: list[float], year: int, out_stem: Path) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    fig = plt.figure(figsize=(8.8, 4.6))
    ax = fig.add_subplot(111)
    _ = ax.grid(axis="x", visible=False)

    xs = list(range(len(MONTH_NAMES)))
    max_y = max([*bot_a, *bot_b, 1.0])
    ya_end = bot_a[-1] if bot_a else 0.0
    yb_end = bot_b[-1] if bot_b else 0.0
    close_endpoints = bool(bot_a and bot_b and abs(yb_end - ya_end) < max_y * 0.14)
    ya_y = ya_end
    yb_y = yb_end
    va_a = "center"
    va_b = "center"
    if close_endpoints:
        offset = max_y * 0.035
        if yb_end >= ya_end:
            yb_y, va_b = yb_end + offset, "bottom"
            ya_y, va_a = max(0.0, ya_end - offset), "top"
        else:
            ya_y, va_a = ya_end + offset, "bottom"
            yb_y, va_b = max(0.0, yb_end - offset), "top"

    if bot_a:
        _ = ax.plot(xs, bot_a, linewidth=2.0, color="#9CA3AF", marker="o", markersize=4)
        _ = ax.text(11.2, ya_y, f"{year - 1} (Dec-Nov)", color="#6B7280", va=va_a, fontsize=8.8)
    if bot_b:
        _ = ax.plot(xs, bot_b, linewidth=2.6, color="#2563EB", marker="o", markersize=4.5)
        _ = ax.text(
            11.2,
            yb_y,
            f"{year} (Dec-Nov)",
            color="#2563EB",
            fontweight="bold",
            va=va_b,
            fontsize=8.8,
        )

    _ = ax.set_xticks(xs)
    _ = ax.set_xticklabels(list(MONTH_NAMES))
    _ = ax.set_xlim(-0.3, 13.4)
    _ = ax.set_ylim(0, max_y * 1.25)
    _ = ax.set_ylabel("Bot Commits (% of Total)")
    _ = ax.set_title(
        f"Bot-to-human commit share across equal 12-month windows ({year} Wrapped)",
        loc="left",
        fontsize=12.5,
        fontweight="bold",
        color="#111827",
        pad=24,
    )
    _ = ax.text(
        0.0,
        1.02,
        f"Monthly bot commits (%) overlaid Dec-Nov: {year - 1} vs. {year}",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=9.0,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(ax, f"{year} Wrapped")
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def _render_retention_slopegraph(ret_a: dict[str, float], ret_b: dict[str, float], year: int, out_stem: Path) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    fig = plt.figure(figsize=(8.8, 4.8))
    ax = fig.add_subplot(111)
    _ = ax.grid(axis="x", visible=False)

    tier_colors = ("#D94E34", "#2563EB", "#059669", "#7C3AED")
    left_endpoints: list[tuple[float, float, str, str]] = []
    right_endpoints: list[tuple[float, float, str, str, bool]] = []
    for idx, tier in enumerate(SIZE_TIER_ORDER):
        val_a = ret_a.get(tier)
        val_b = ret_b.get(tier)
        if val_a is None and val_b is None:
            continue
        ya = val_a if val_a is not None else (val_b or 0.0)
        yb = val_b if val_b is not None else (val_a or 0.0)
        color = tier_colors[idx % len(tier_colors)]
        _ = ax.plot([0, 1], [ya, yb], color=color, linewidth=2.4, marker="o", markersize=6)
        left_endpoints.append((0.0, ya, f"{ya:.1f}%", color))
        right_endpoints.append((1.0, yb, f"{yb:.1f}%  {tier}", color, True))

    left_ordered = sorted(left_endpoints, key=lambda item: item[1])
    placed_left: list[float] = []
    for _, y_val, _, _ in left_ordered:
        adj_y = max(3.0, min(104.0, y_val))
        if placed_left and adj_y - placed_left[-1] < 6.5:
            adj_y = min(104.0, placed_left[-1] + 6.5)
        placed_left.append(adj_y)
    for idx in range(len(placed_left) - 2, -1, -1):
        if placed_left[idx + 1] - placed_left[idx] < 6.5:
            placed_left[idx] = max(3.0, placed_left[idx + 1] - 6.5)
    for (_, _, label, color), adj_y in zip(left_ordered, placed_left, strict=True):
        _ = ax.text(-0.04, adj_y, label, ha="right", va="center", fontsize=8.6, color=color, fontweight="bold")

    generate_quarterly_report.place_direct_labels(
        ax,
        right_endpoints,
        max_x=1.0,
        y_bounds=(0.0, 108.0),
        x_pad=0.04,
        fontsize=8.6,
        min_gap_frac=0.065,
    )

    _ = ax.set_xticks([0, 1])
    _ = ax.set_xticklabels([f"{year - 1}\n(Dec {year - 2}-Nov {year - 1})", f"{year}\n(Dec {year - 1}-Nov {year})"])
    _ = ax.set_xlim(-0.22, 1.68)
    _ = ax.set_ylim(0, 108)
    _ = ax.set_ylabel("12-Month Source Code Retention (%)")
    _ = ax.set_title(
        f"12-month code retention by codebase size tier ({year} Wrapped)",
        loc="left",
        fontsize=12.5,
        fontweight="bold",
        color="#111827",
        pad=24,
    )
    _ = ax.text(
        0.0,
        1.02,
        "Tiers by start-of-year source lines: Small (<10k), Medium (10k-100k), Large (100k-1M), Monorepo (>1M)",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.8,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(ax, f"{year} Wrapped")
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def _render_stack_migrations_chart(
    stack_migrations: list[JsonDict],
    year: int,
    out_stem: Path,
) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    pairs = (
        ("black", "ruff", "Python Formatting / Linting"),
        ("pandas", "polars", "Python DataFrames"),
        ("requests", "httpx", "Python HTTP Clients"),
        ("moment", "dayjs", "JS Date Libraries"),
    )
    fig, axes = plt.subplots(2, 2, figsize=(9.2, 6.2), sharex=True)
    flat_axes = [axes[0][0], axes[0][1], axes[1][0], axes[1][1]]

    if stack_migrations:
        xs = [_as_int(r["snap_year"]) for r in stack_migrations]
        x_pad = max(0.8, (max(xs) - min(xs)) * 0.25)
        for ax, (incumbent, challenger, panel_title) in zip(flat_axes, pairs, strict=True):
            _ = ax.grid(axis="x", visible=False)
            y_inc = [_as_int(r[incumbent]) for r in stack_migrations]
            y_cha = [_as_int(r[challenger]) for r in stack_migrations]
            _ = ax.plot(xs, y_inc, color="#64748B", linewidth=2.0, marker="o", markersize=4)
            _ = ax.plot(xs, y_cha, color="#D94E34", linewidth=2.4, marker="o", markersize=4.5)
            max_y = max(max(y_inc, default=0), max(y_cha, default=0), 1)
            y_top = max_y * 1.25
            _ = ax.set_xlim(min(xs) - 0.3, max(xs) + x_pad)
            _ = ax.set_ylim(0, y_top)
            generate_quarterly_report.place_direct_labels(
                ax,
                [
                    (float(xs[-1]), float(y_inc[-1]), f"{incumbent} ({y_inc[-1]})", "#64748B", False),
                    (float(xs[-1]), float(y_cha[-1]), f"{challenger} ({y_cha[-1]})", "#D94E34", True),
                ],
                max_x=float(max(xs)),
                y_bounds=(0.0, y_top),
                x_pad=0.14,
                fontsize=8.0,
                min_gap_frac=0.14,
            )
            _ = ax.set_title(panel_title, loc="left", fontsize=10.0, fontweight="bold", color="#1F2937")
    else:
        for ax in flat_axes:
            _ = ax.text(0.5, 0.5, "No manifest migration data", ha="center", va="center")

    _ = fig.suptitle(
        f"Challenger tooling gained share against incumbents through {year}",
        x=0.06,
        y=0.97,
        ha="left",
        fontsize=12.5,
        fontweight="bold",
        color="#111827",
    )
    _ = fig.text(
        0.06,
        0.92,
        "Repositories declaring each package in manifests by year (challenger in red) | @Asifdotexe",
        ha="left",
        fontsize=8.8,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(flat_axes[-1], f"{year} Wrapped")
    fig.tight_layout(rect=(0.0, 0.0, 1.0, 0.90))
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def _render_dependency_bloat_chart(
    dependency_bloat: list[JsonDict],
    year: int,
    out_stem: Path,
) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    fig = plt.figure(figsize=(8.8, 4.5))
    ax = fig.add_subplot(111)
    _ = ax.grid(axis="x", visible=False)

    if dependency_bloat:
        xs = [_as_int(r["snap_year"]) for r in dependency_bloat]
        y_med = [_as_float(r["median_packages_per_repo"]) for r in dependency_bloat]
        y_avg = [_as_float(r["avg_packages_per_repo"]) for r in dependency_bloat]
        _ = ax.plot(xs, y_avg, color="#94A3B8", linewidth=2.0, linestyle="--", marker="o", markersize=4.5)
        _ = ax.plot(xs, y_med, color="#2563EB", linewidth=2.6, marker="o", markersize=5.5)
        y_top = max(max(y_avg, default=1.0), max(y_med, default=1.0)) * 1.28
        _ = ax.set_xlim(min(xs) - 0.3, max(xs) + max(1.3, (max(xs) - min(xs)) * 0.24))
        _ = ax.set_ylim(0, y_top)
        generate_quarterly_report.place_direct_labels(
            ax,
            [
                (float(xs[-1]), y_avg[-1], f"Mean ({y_avg[-1]:.1f})", "#64748B", False),
                (float(xs[-1]), y_med[-1], f"Median ({y_med[-1]:.1f})", "#2563EB", True),
            ],
            max_x=float(max(xs)),
            y_bounds=(0.0, y_top),
            x_pad=0.14,
            fontsize=8.6,
            min_gap_frac=0.10,
        )
        title = f"Median dependency footprint reached {y_med[-1]:.1f} packages per repo in {year}"
    else:
        _ = ax.text(0.5, 0.5, "No dependency manifest records available", ha="center", va="center")
        title = f"Average Dependencies per Repository ({year} Wrapped)"

    _ = ax.set_xlabel("Snapshot Year")
    _ = ax.set_ylabel("Unique Packages per Repo")
    _ = ax.set_title(title, loc="left", fontsize=12.5, fontweight="bold", color="#111827", pad=24)
    _ = ax.text(
        0.0,
        1.02,
        "Unique declared dependencies per repository across manifest snapshots | @Asifdotexe",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.8,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(ax, f"{year} Wrapped")
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


_SIDENOTE_OPEN_RE = re.compile(r'\{%\s*sidenote\s+"([a-z0-9-]+)"\s*%\}')
_SIDENOTE_CLOSE_RE = re.compile(r"\{%\s*endsidenote\s*%\}")


def _validate_wrapped_report(
    markdown_text: str,
    png_paths: list[Path],
    expected_title: str,
    expected_eyebrow: str,
) -> None:
    for token in ("{{", "${", "NaN"):
        if token in markdown_text:
            raise ValueError(f"Wrapped integrity check failed: found forbidden token '{token}'")

    required_boilerplate = (
        "---\nlayout: post\n",
        "author: Asif Sayyed\n",
        "  - yearly\n  - theseus\n",
        "<style>\n.post-header h1 {",
    )
    for snippet in required_boilerplate:
        if snippet not in markdown_text:
            raise ValueError(f"Wrapped integrity check failed: missing Eleventy boilerplate '{snippet.strip()}'")

    required_headings = (
        "## Abstract",
        "## 1. Introduction",
        "### 1.1 Metric and Size-Tier Definitions",
        "## 2. Methodology: Equal-Horizon Matched Cohort Design",
        "## 3. Empirical Findings",
        "## 4. Discussion and Threats to Validity",
        "## 5. Conclusion and Reproducibility",
        "## References",
    )
    for heading in required_headings:
        if heading not in markdown_text:
            raise ValueError(f"Wrapped integrity check failed: missing section '{heading}'")

    for fig_idx in range(1, 7):
        if f"Figure {fig_idx}" not in markdown_text:
            raise ValueError(f"Wrapped integrity check failed: missing reference to 'Figure {fig_idx}'")

    open_ids = _SIDENOTE_OPEN_RE.findall(markdown_text)
    close_count = len(_SIDENOTE_CLOSE_RE.findall(markdown_text))
    if len(open_ids) != close_count:
        raise ValueError(
            f"Wrapped integrity check failed: mismatched sidenote tags ({len(open_ids)} open vs {close_count} close)"
        )
    if len(set(open_ids)) != len(open_ids):
        raise ValueError("Wrapped integrity check failed: duplicate sidenote ID detected")

    report_banner.validate_banner_svg(markdown_text, expected_title, expected_eyebrow)
    for png_path in png_paths:
        data = png_path.read_bytes()
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError(f"Invalid PNG output: {png_path}")


def generate_annual_report(
    warehouse_dir: Path | None = None,
    output_dir: Path | None = None,
    year: int = 2026,
    base_sample_path: Path | None = None,
    asset_prefix: str = "wrapped_charts",
) -> tuple[Path, list[Path]]:
    """Generate the formal year-end Wrapped report and 6 SWD PNG charts."""
    resolved_warehouse = warehouse_dir or Path("warehouse")
    resolved_out = output_dir or (resolved_warehouse / "reports")
    charts_dir = resolved_out / "wrapped_charts"

    base_sample_meta: JsonDict | None = None
    with tempfile.TemporaryDirectory() as tmp_dir:
        active_warehouse = resolved_warehouse
        if base_sample_path is not None:
            filtered_dir = Path(tmp_dir) / "filtered_warehouse"
            base_sample_meta = freeze_base_sample.prepare_filtered_warehouse(
                resolved_warehouse, base_sample_path, filtered_dir
            )
            active_warehouse = filtered_dir
        metrics = _fetch_wrapped_metrics(active_warehouse, year)
        hyp_res = evaluate_hypotheses.evaluate_hypotheses(active_warehouse)
    a_start, a_end = cast(tuple[str, str], metrics["a_range"])
    b_start, b_end = cast(tuple[str, str], metrics["b_range"])
    languages_yoy = cast(list[JsonDict], metrics["languages_yoy"])
    top_packages = cast(list[JsonDict], metrics["top_packages"])
    package_movers = cast(list[JsonDict], metrics["package_movers"])
    bot_a = cast(list[float], metrics["bot_a"])
    bot_b = cast(list[float], metrics["bot_b"])
    ret_a = cast(dict[str, float], metrics["ret_a"])
    ret_b = cast(dict[str, float], metrics["ret_b"])
    theseus_abs = cast(list[JsonDict], metrics["theseus_abs"])
    theseus_rel = cast(list[JsonDict], metrics["theseus_rel"])
    stack_migrations = cast(list[JsonDict], metrics["stack_migrations"])
    dependency_bloat = cast(list[JsonDict], metrics["dependency_bloat"])

    lang_stem = charts_dir / "wrapped_languages_yoy"
    pkg_stem = charts_dir / "wrapped_packages"
    bot_stem = charts_dir / "wrapped_bot_ratio"
    ret_stem = charts_dir / "wrapped_retention_by_size"
    mig_stem = charts_dir / "wrapped_stack_migrations"
    bloat_stem = charts_dir / "wrapped_dependency_bloat"

    _render_languages_chart(languages_yoy, year, lang_stem)
    _render_packages_chart(top_packages, year, pkg_stem)
    _render_bot_ratio_chart(bot_a, bot_b, year, bot_stem)
    _render_retention_slopegraph(ret_a, ret_b, year, ret_stem)
    _render_stack_migrations_chart(stack_migrations, year, mig_stem)
    _render_dependency_bloat_chart(dependency_bloat, year, bloat_stem)

    gainers = [item for item in languages_yoy if _as_float(item["share_delta_pp"]) > 0][:3]
    losers = sorted(
        [item for item in languages_yoy if _as_float(item["share_delta_pp"]) < 0],
        key=lambda item: _as_float(item["share_delta_pp"]),
    )[:3]

    img_prefix = asset_prefix.rstrip("/") or "wrapped_charts"
    today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    matched_n = _as_int(metrics["matched_repo_count"])
    bot_avg_a = sum(bot_a) / max(len(bot_a), 1)
    bot_avg_b = sum(bot_b) / max(len(bot_b), 1)

    base_sample_note = ""
    if base_sample_meta is not None:
        sha_short = str(base_sample_meta.get("base_sample_sha256", ""))[:12]
        expected_n = base_sample_meta.get("expected_repos", 0)
        sample_id = base_sample_meta.get("base_sample_id", "base_sample")
        base_sample_note = (
            '{% sidenote "base-sample" %}Evaluated on the fixed longitudinal base sample '
            + f"(`{sample_id}`, N = {expected_n}, SHA-256 prefix `{sha_short}`) to prevent "
            + "year-over-year sample drift.{% endsidenote %}"
        )

    eyebrow_text = f"ANNUAL WRAPPED · {year}"
    banner_title = f"The Theseus Index: {year} Wrapped"
    stats_badge = f"{matched_n:,} MATCHED REPOS · DEC-NOV"
    banner_svg = report_banner.render_theseus_banner_svg(
        eyebrow=eyebrow_text,
        title=banner_title,
        subtitle="Empirical Data on Code Longevity, Half-Life & Churn",
        release_date=today_iso,
        stats_badge=stats_badge,
    )
    excerpt_text = (
        f"Year-end comparative survival, dependency, and automation analysis across {matched_n} "
        + f"matched open-source repositories over equal 12-month windows ({year - 1} vs. {year})."
    )
    lines: list[str] = [
        "---",
        "layout: post",
        f'title: "The Theseus Index: {year} Wrapped (Annual Year-over-Year Analysis)"',
        "author: Asif Sayyed",
        f"date: {today_iso}",
        f'excerpt: "{excerpt_text}"',
        "tags:",
        "  - yearly",
        "  - theseus",
        "---",
        "<style>",
        ".post-header h1 {",
        "    font-size: 35px;",
        "}",
        ".post pre,",
        ".post code {",
        "    background-color: #EEEEFF;",
        "    font-size: 13px; /* make code smaller for this post... */",
        "}",
        "</style>",
        "",
        banner_svg,
        "",
        "## Abstract",
        "Year-end comparisons of open-source ecosystems can be skewed by incomplete December snapshots "
        + f"and shifting repository samples. This {year} Wrapped report tracks {matched_n} matched "
        + f"repositories observed across two equal 12-month windows: {year - 1} (`{a_start}` to "
        + f"`{a_end}`) and {year} (`{b_start}` to `{b_end}`). Across those paired cohorts, it compares "
        + "programming language share, package adoption, automated bot commit share "
        + f"({bot_avg_a:.2f}% in {year - 1} vs. {bot_avg_b:.2f}% in {year}), 12-month source retention "
        + "by codebase size tier, non-bulk churn, and long-term dependency counts.",
        "",
        "## 1. Introduction",
        "Project Theseus (`theseus-dockyard`) measures how quickly open-source repositories rewrite or "
        + "delete previously authored lines of code. While quarterly editions examine multi-year survival "
        + "curves, this annual Wrapped edition isolates year-over-year changes between two equal "
        + f"12-month spans ({year - 1} vs. {year}) on the same matched repositories {base_sample_note}.",
        "",
        "For example, if a matched repository held 100,000 source lines at the start of December "
        + f"{year - 1} and 85,000 of those lines remained untouched by November {year}, its 12-month "
        + "retention is 85.0%. Tracking this ratio alongside language share shifts, manifest declarations, "
        + "and bot commit volume shows how engineering workflows change from one year to the next.",
        "",
        "### 1.1 Metric and Size-Tier Definitions",
        "Table 0 defines the terms and size-tier thresholds used in this report:",
        "",
        "| Term / Tier | Definition | Interpretation |",
        "| :--- | :--- | :--- |",
        "| Matched Repositories | Repositories observed in both `Dec-Nov` windows | "
        + "Removes composition bias when comparing two years. |",
        "| Share Shift (`pp`) | Percentage-point change in total source lines | "
        + "Positive values mean a language gained share of the corpus. |",
        "| `Small` / `Medium` / `Large` / `Monorepo` | `<10k`, `10k-100k`, `100k-1M`, `>1M` source lines | "
        + "Assigned from start-of-window source line count. |",
        "| 12-Month Retention (%) | Pre-window lines surviving to window end | "
        + "Higher percentages mean lower annual rewrite rates. |",
        "| Non-Bulk Churn | Lines added plus deleted outside bulk-formatter spikes | "
        + "Separates manual engineering rewrites from mass formatting. |",
        "",
        "## 2. Methodology: Equal-Horizon Matched Cohort Design",
        "Publishing an annual report in December creates a partial-month truncation problem for "
        + f"December {year}. To keep the windows strictly equal, both periods span 12 full months: "
        + f"`{a_start}` through `{a_end}` ({year - 1}) and `{b_start}` through `{b_end}` ({year}) "
        + '{% sidenote "equal-horizon" %}Dropping partial December data keeps incomplete commit logs '
        + "from artificially lowering year-end churn and dependency counts.{% endsidenote %}.",
        "",
        "Only repositories with snapshots in both windows (`N = "
        + f"{matched_n}`) enter the comparative language and retention tables. Retention in each "
        + "12-month window tracks lines authored before the window starts that survive to its final "
        + "month "
        + '{% sidenote "retention-def" %}Capping survival at 100% absorbs minor blame-attribution '
        + "reassignments within the same file.{% endsidenote %}.",
        "",
        "## 3. Empirical Findings",
        "### 3.1 Language Share Shifts",
        "Table 1 and Figure 1 report the three fastest-growing and three fastest-declining programming "
        + f"languages by share of total source lines between {year - 1} and {year}.",
        "",
        f"| Language | {year - 1} Share | {year} Share | Share Shift |",
        "| :--- | ---: | ---: | ---: |",
    ]
    for item in [*gainers, *losers]:
        lines.append(
            f"| `{item['language']}` | {item['share_a_pct']}% | {item['share_b_pct']}% | "
            + f"{_as_float(item['share_delta_pp']):+.2f} pp |"
        )
    if not gainers and not losers:
        lines.append("| _None_ | 0% | 0% | 0.00 pp |")
    lines.extend(
        [
            "",
            f"![Figure 1: Language Share Shift]({img_prefix}/wrapped_languages_yoy.png)",
            "",
            (
                "*Figure 1: Percentage-point change in source line share across matched repositories "
                f"({year - 1} vs. {year}).*"
            ),
            "",
            "Positive shifts mark languages that took a larger share of newly written or retained code across "
            + "the matched corpus; negative shifts mark relative contraction.",
            "",
        ]
    )

    lines.extend(
        [
            "### 3.2 Top Packages and Fastest-Rising Dependencies",
            f"Table 2 and Figure 2 rank the top three declared packages per ecosystem in {year}.",
            "",
            f"| Ecosystem | Package | Repos ({year}) |",
            "| :--- | :--- | ---: |",
        ]
    )
    for pkg in top_packages:
        lines.append(f"| `{pkg['ecosystem']}` | `{pkg['package']}` | {pkg['repos_b']} |")
    if not top_packages:
        lines.append("| _None_ | _None_ | 0 |")
    lines.extend(
        [
            "",
            f"![Figure 2: Top Packages by Ecosystem]({img_prefix}/wrapped_packages.png)",
            "",
            f"*Figure 2: Top three declared packages per ecosystem sorted by adoption in {year}.*",
            "",
        ]
    )

    if package_movers:
        lines.extend(
            [
                f"Table 3 lists the fastest-rising dependencies between {year - 1} and {year}.",
                "",
                f"| Ecosystem | Package | {year - 1} Repos | {year} Repos | Delta |",
                "| :--- | :--- | ---: | ---: | ---: |",
            ]
        )
        for mv in package_movers:
            lines.append(
                f"| `{mv['ecosystem']}` | `{mv['package']}` | {mv['repos_a']} | {mv['repos_b']} | "
                + f"{_as_int(mv['delta']):+} |"
            )
        lines.extend(
            [
                "",
                "Rising manifest counts show which libraries gained adoption across active repositories "
                + "over the past twelve months.",
                "",
            ]
        )

    bot_delta = bot_avg_b - bot_avg_a
    bot_dir = "increased" if bot_delta >= 0 else "decreased"
    lines.extend(
        [
            "### 3.3 Automated Bot Commit Share",
            f"Across the matched 12-month windows, average monthly bot commit share {bot_dir} from "
            + f"{bot_avg_a:.2f}% in {year - 1} to {bot_avg_b:.2f}% in {year} "
            + '{% sidenote "bot-detection" %}Bot commits are identified from commit author names and '
            + "emails matching `[bot]`, `dependabot`, or `renovate`.{% endsidenote %}. "
            + "Figure 3 overlays monthly bot commit percentages across both periods.",
            "",
            f"![Figure 3: Bot Commit Ratio]({img_prefix}/wrapped_bot_ratio.png)",
            "",
            (
                "*Figure 3: Monthly share of commits authored by automated dependency and CI bots "
                f"({year - 1} vs. {year}).*"
            ),
            "",
            "### 3.4 Twelve-Month Code Retention by Codebase Size",
            "Table 4 and Figure 4 compare 12-month pre-window source line retention across codebase size tiers.",
            "",
            f"| Size Tier | {year - 1} Retention | {year} Retention |",
            "| :--- | ---: | ---: |",
        ]
    )
    for tier in SIZE_TIER_ORDER:
        va = f"{ret_a[tier]:.1f}%" if tier in ret_a else "N/A"
        vb = f"{ret_b[tier]:.1f}%" if tier in ret_b else "N/A"
        lines.append(f"| {tier} | {va} | {vb} |")
    lines.extend(
        [
            "",
            f"![Figure 4: Retention by Codebase Size]({img_prefix}/wrapped_retention_by_size.png)",
            "",
            "*Figure 4: Twelve-month source code retention (%) across Small, Medium, Large, and Monorepo tiers.*",
            "",
            "Comparing retention slopes across size tiers shows whether larger monorepos hold onto older "
            + "code longer than smaller, faster-moving repositories.",
            "",
        ]
    )

    lines.extend(
        [
            "### 3.5 Ship of Theseus Churn Highlights",
            "Table 5 identifies the repositories with the highest absolute and relative non-bulk line churn "
            + f"during {year}, excluding flagged bulk-formatter events.",
            "",
            "| Award Basis | Top Repository | Metric |",
            "| :--- | :--- | ---: |",
        ]
    )
    if theseus_abs:
        top_abs = theseus_abs[0]
        lines.append(f"| Most total lines churned | `{top_abs['repo_id']}` | {top_abs['total_churn']} lines |")
    if theseus_rel:
        top_rel = theseus_rel[0]
        lines.append(f"| Highest % codebase turnover | `{top_rel['repo_id']}` | {top_rel['turnover_pct']}% |")
    if not theseus_abs and not theseus_rel:
        lines.append("| _None_ | _None_ | 0 |")
    lines.extend(
        [
            "",
            "High absolute churn comes from large-scale feature expansion or refactors in big codebases, "
            + "while high relative turnover points to smaller repositories going through near-total rewrites.",
            "",
            "### 3.6 Ecosystem Tooling Migrations and Dependency Footprint",
            "Figure 5 compares annual adoption curves for competing Python and JavaScript tools, and "
            + "Figure 6 tracks median and mean unique package counts per repository over time.",
            "",
            f"![Figure 5: Stack Migrations]({img_prefix}/wrapped_stack_migrations.png)",
            "",
            "*Figure 5: Annual repository counts for incumbent versus challenger tooling pairs.*",
            "",
            f"![Figure 6: Dependency Bloat Over Time]({img_prefix}/wrapped_dependency_bloat.png)",
            "",
            "*Figure 6: Median and mean unique declared packages per repository by snapshot year.*",
            "",
            "### 3.7 Confirmatory Hypotheses (H1-H6)",
            "Alongside the 12-month Wrapped window, Table 6 tests six structural codebase hypotheses on the "
            + "matched base sample at $t = 12$ months with Holm-Bonferroni correction ($\\alpha = 0.05$):",
            "",
            "| ID | Question | Test | Samples (A / B) | Effect Size | Adjusted p | Verdict |",
            "| :--- | :--- | :--- | ---: | ---: | ---: | :--- |",
        ]
    )
    for h in cast(list[JsonDict], hyp_res.get("hypotheses") or []):
        eff = h.get("effect_size")
        eff_str = f"{h['effect_label']} = {eff:+.4f}" if isinstance(eff, (int, float)) else "N/A"
        padj = h.get("p_adj")
        padj_str = f"`{padj:.4f}`" if isinstance(padj, (int, float)) else "N/A"
        lines.append(
            f"| **{h['id']}** | {h['question']} | {h['test']} | {h['n_a']} / {h['n_b']} | "
            + f"{eff_str} | {padj_str} | {h['verdict']} |"
        )
    lines.extend(
        [
            "",
            "## 4. Discussion and Threats to Validity",
            "Both comparison windows end in November to avoid partial December data, so late-December "
            + "release bursts roll into the next annual edition. Dependency counts are read from explicit "
            + "manifest files (`pyproject.toml`, `requirements*.txt`, `package.json`, `Cargo.toml`, "
            + "`go.mod`) and exclude transitive lockfile trees. Finally, automated commits authored under "
            + "ordinary human service accounts are not matched by the bot-identifier heuristics.",
            "",
            "## 5. Conclusion and Reproducibility",
            f"Across {matched_n} matched repositories, this {year} Wrapped report measures year-over-year "
            + "changes in language share, bot commit activity, retention by size tier, and dependency "
            + "tooling. The pipeline builds all figures and tables deterministically from the versioned "
            + "Parquet warehouse and frozen base sample.",
            "",
            "### 5.1 Reproduction Steps",
            "Reproduce the Wrapped tables, charts, and confirmatory hypothesis tests from the Parquet warehouse:",
            "",
            "```bash",
            "uv run python scripts/evaluate_hypotheses.py "
            + "--warehouse-dir warehouse --base-sample samples/base_sample.json",
            f"uv run python scripts/generate_annual_report.py --warehouse-dir warehouse --year {year} "
            + "--base-sample samples/base_sample.json",
            "```",
            "",
            "## References",
            '[1] M. M. Lehman, "Programs, life cycles, and laws of software evolution," '
            + "Proc. IEEE, vol. 68, no. 9, pp. 1060-1076, Sep. 1980.",
            '[2] R. Bird et al., "The promises and perils of mining Git," '
            + "in Proc. MSR, 2009, pp. 1-10.",
            '[3] A. Sayyed, "Project Theseus: Stratified Open-Source Code Survival Dataset and Engine," '
            + "GitHub, 2026.",
            "",
        ]
    )

    report_text = "\n".join(lines)
    png_paths = [
        lang_stem.with_suffix(".png"),
        pkg_stem.with_suffix(".png"),
        bot_stem.with_suffix(".png"),
        ret_stem.with_suffix(".png"),
        mig_stem.with_suffix(".png"),
        bloat_stem.with_suffix(".png"),
    ]
    _validate_wrapped_report(report_text, png_paths, banner_title, eyebrow_text)

    resolved_out.mkdir(parents=True, exist_ok=True)
    report_path = resolved_out / f"annual_report_{year}.md"
    _ = report_path.write_text(report_text, encoding="utf-8")
    return report_path, png_paths


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the year-end Wrapped report."""
    parser = argparse.ArgumentParser(description="Generate The Theseus Index Wrapped report and SWD PNG charts.")
    _ = parser.add_argument("--warehouse-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument("--output-dir", type=Path, default=None)
    _ = parser.add_argument("--year", type=int, default=2026)
    _ = parser.add_argument(
        "--base-sample",
        type=str,
        default=None,
        help=(
            "Optional base_sample.json path (defaults to samples/base_sample.json "
            "if present; pass 'none' for full warehouse)."
        ),
    )
    _ = parser.add_argument(
        "--asset-prefix",
        type=str,
        default="wrapped_charts",
        help="Image path prefix in Markdown (default 'wrapped_charts').",
    )
    return parser.parse_args(argv)


def main() -> int:
    """Run year-end Wrapped generator CLI."""
    args = parse_args()
    base_sample = freeze_base_sample.resolve_base_sample_path(
        cast(str | None, args.base_sample),
        default_if_exists=True,
    )
    try:
        report_path, pngs = generate_annual_report(
            warehouse_dir=cast(Path, args.warehouse_dir),
            output_dir=cast(Path | None, args.output_dir),
            year=cast(int, args.year),
            base_sample_path=base_sample,
            asset_prefix=cast(str, args.asset_prefix),
        )
    except (FileNotFoundError, ValueError, duckdb.Error) as error:
        print(f"[FAIL] Wrapped generation failed: {error}", file=sys.stderr)
        return 1

    print(f"[OK]   Wrote {report_path} with {len(pngs)} SWD PNG charts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

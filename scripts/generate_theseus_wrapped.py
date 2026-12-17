"""Generate the recurring Dec 31 'State of Software Entropy Wrapped' report and SWD charts."""
# pyright: reportUnknownMemberType=false

from __future__ import annotations

import argparse
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import cast

import duckdb
import matplotlib
from matplotlib import pyplot as plt

matplotlib.use("Agg")

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import freeze_base_sample, generate_report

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
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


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
                    "language": generate_report.format_lang_label(raw_lang),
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
    }


def _render_languages_chart(languages_yoy: list[JsonDict], year: int, out_stem: Path) -> None:
    generate_report.apply_swd_rcparams()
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
    generate_report.add_watermark(ax, f"{year} Wrapped")
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".svg"), format="svg")
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160)
    plt.close(fig)


def _render_packages_chart(top_packages: list[JsonDict], year: int, out_stem: Path) -> None:
    generate_report.apply_swd_rcparams()
    fig = plt.figure(figsize=(8.8, 5.0))
    ax = fig.add_subplot(111)
    _ = ax.grid(False)
    _ = ax.spines["bottom"].set_visible(False)
    _ = ax.set_xticks([])

    items = list(reversed(top_packages))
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
        f"Top 3 packages per ecosystem across open-source manifests ({year} Wrapped)",
        loc="left",
        fontsize=12.5,
        fontweight="bold",
        color="#111827",
        pad=24,
    )
    _ = ax.text(
        0.0,
        1.02,
        f"Unique repositories declaring each package during Dec {year - 1}–Nov {year}",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=9.0,
        color="#6B7280",
    )
    generate_report.add_watermark(ax, f"{year} Wrapped")
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".svg"), format="svg")
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160)
    plt.close(fig)


def _render_bot_ratio_chart(bot_a: list[float], bot_b: list[float], year: int, out_stem: Path) -> None:
    generate_report.apply_swd_rcparams()
    fig = plt.figure(figsize=(8.8, 4.6))
    ax = fig.add_subplot(111)
    _ = ax.grid(axis="x", visible=False)

    xs = list(range(len(MONTH_NAMES)))
    if bot_a:
        _ = ax.plot(xs, bot_a, linewidth=2.0, color="#9CA3AF", marker="o", markersize=4)
        _ = ax.text(11.2, bot_a[-1], f"{year - 1}\n(Dec–Nov)", color="#6B7280", va="center", fontsize=8.8)
    if bot_b:
        _ = ax.plot(xs, bot_b, linewidth=2.6, color="#2563EB", marker="o", markersize=4.5)
        _ = ax.text(
            11.2,
            bot_b[-1],
            f"{year}\n(Dec–Nov)",
            color="#2563EB",
            fontweight="bold",
            va="center",
            fontsize=8.8,
        )

    _ = ax.set_xticks(xs)
    _ = ax.set_xticklabels(list(MONTH_NAMES))
    _ = ax.set_xlim(-0.3, 12.8)
    max_y = max([*bot_a, *bot_b, 1.0])
    _ = ax.set_ylim(0, max_y * 1.22)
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
        f"Monthly bot commits (%) overlaid Dec–Nov: {year - 1} vs. {year}",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=9.0,
        color="#6B7280",
    )
    generate_report.add_watermark(ax, f"{year} Wrapped")
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".svg"), format="svg")
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160)
    plt.close(fig)


def _render_retention_slopegraph(ret_a: dict[str, float], ret_b: dict[str, float], year: int, out_stem: Path) -> None:
    generate_report.apply_swd_rcparams()
    fig = plt.figure(figsize=(8.8, 4.8))
    ax = fig.add_subplot(111)
    _ = ax.grid(axis="x", visible=False)

    tier_colors = ("#D94E34", "#2563EB", "#059669", "#7C3AED")
    for idx, tier in enumerate(SIZE_TIER_ORDER):
        val_a = ret_a.get(tier)
        val_b = ret_b.get(tier)
        if val_a is None and val_b is None:
            continue
        ya = val_a if val_a is not None else (val_b or 0.0)
        yb = val_b if val_b is not None else (val_a or 0.0)
        color = tier_colors[idx % len(tier_colors)]
        _ = ax.plot([0, 1], [ya, yb], color=color, linewidth=2.4, marker="o", markersize=6)
        _ = ax.text(-0.04, ya, f"{ya:.1f}%", ha="right", va="center", fontsize=8.6, color=color, fontweight="bold")
        _ = ax.text(
            1.04,
            yb,
            f"{yb:.1f}%  {tier}",
            ha="left",
            va="center",
            fontsize=8.6,
            color=color,
            fontweight="bold",
        )

    _ = ax.set_xticks([0, 1])
    _ = ax.set_xticklabels([f"{year - 1}\n(Dec {year - 2}–Nov {year - 1})", f"{year}\n(Dec {year - 1}–Nov {year})"])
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
        "Tiers by start-of-year source lines: Small (<10k), Medium (10k–100k), Large (100k–1M), Monorepo (>1M)",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.8,
        color="#6B7280",
    )
    generate_report.add_watermark(ax, f"{year} Wrapped")
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".svg"), format="svg")
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160)
    plt.close(fig)


def generate_theseus_wrapped(
    warehouse_dir: Path | None = None,
    output_dir: Path | None = None,
    year: int = 2026,
    base_sample_path: Path | None = None,
) -> tuple[Path, list[Path]]:
    """Generate the year-end Wrapped Markdown report and 4 SWD charts."""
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

    lang_stem = charts_dir / "wrapped_languages_yoy"
    pkg_stem = charts_dir / "wrapped_packages"
    bot_stem = charts_dir / "wrapped_bot_ratio"
    ret_stem = charts_dir / "wrapped_retention_by_size"

    _render_languages_chart(languages_yoy, year, lang_stem)
    _render_packages_chart(top_packages, year, pkg_stem)
    _render_bot_ratio_chart(bot_a, bot_b, year, bot_stem)
    _render_retention_slopegraph(ret_a, ret_b, year, ret_stem)

    gainers = [item for item in languages_yoy if _as_float(item["share_delta_pp"]) > 0][:3]
    losers = sorted(
        [item for item in languages_yoy if _as_float(item["share_delta_pp"]) < 0],
        key=lambda item: _as_float(item["share_delta_pp"]),
    )[:3]

    lines: list[str] = [
        f"# Theseus Software Entropy Wrapped ({year})",
        "",
        "By Asif Sayyed ([hello@sayyedasif.com](mailto:hello@sayyedasif.com) | "
        + "[GitHub](https://github.com/Asifdotexe) | "
        + "[LinkedIn](https://www.linkedin.com/in/sayyedasif/))",
        "",
        f"To compare {year - 1} and {year} fairly without partial-December bias, both windows cover "
        + f"exactly 12 full months: {year - 1} (`{a_start}` to `{a_end}`) and {year} (`{b_start}` to `{b_end}`), "
        + f"measured across {metrics['matched_repo_count']} matched repositories present in both periods.",
        "",
        "## 1. Top 3 growing and top 3 declining languages (by source share)",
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
    lines.extend(["", "![Language Share Shift](wrapped_charts/wrapped_languages_yoy.svg)", ""])

    lines.extend(
        [
            "## 2. Top packages and biggest movers",
            f"| Ecosystem | Package | Repos ({year}) |",
            "| :--- | :--- | ---: |",
        ]
    )
    for pkg in top_packages:
        lines.append(f"| `{pkg['ecosystem']}` | `{pkg['package']}` | {pkg['repos_b']} |")
    if not top_packages:
        lines.append("| _None_ | _None_ | 0 |")
    lines.extend(["", "![Top Packages](wrapped_charts/wrapped_packages.svg)", ""])

    if package_movers:
        lines.extend(
            [
                f"### Fastest-Rising Packages ({year - 1} to {year})",
                f"| Ecosystem | Package | {year - 1} Repos | {year} Repos | Delta |",
                "| :--- | :--- | ---: | ---: | ---: |",
            ]
        )
        for mv in package_movers:
            lines.append(
                f"| `{mv['ecosystem']}` | `{mv['package']}` | {mv['repos_a']} | {mv['repos_b']} | "
                + f"{_as_int(mv['delta']):+} |"
            )
        lines.append("")

    lines.extend(
        [
            "## 3. Bot-to-human commit ratio",
            f"Average monthly bot commit share moved from {sum(bot_a) / max(len(bot_a), 1):.2f}% in {year - 1} "
            + f"to {sum(bot_b) / max(len(bot_b), 1):.2f}% in {year}.",
            "",
            "![Bot Commit Ratio](wrapped_charts/wrapped_bot_ratio.svg)",
            "",
            "## 4. 12-month code retention by codebase size",
            "Tiers are assigned by start-of-period source lines: Small (<10k lines), Medium (10k-100k), "
            + "Large (100k-1M), and Monorepo (>1M).",
            "",
            f"| Size Tier | {year - 1} Retention | {year} Retention |",
            "| :--- | ---: | ---: |",
        ]
    )
    for tier in SIZE_TIER_ORDER:
        va = f"{ret_a[tier]:.1f}%" if tier in ret_a else "N/A"
        vb = f"{ret_b[tier]:.1f}%" if tier in ret_b else "N/A"
        lines.append(f"| {tier} | {va} | {vb} |")
    lines.extend(["", "![Retention by Codebase Size](wrapped_charts/wrapped_retention_by_size.svg)", ""])

    lines.extend(
        [
            "## 5. Ship of Theseus awards (clean non-bulk rewrites)",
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
    lines.append("")

    if base_sample_meta is not None:
        sha_short = str(base_sample_meta.get("base_sample_sha256", ""))[:12]
        expected_n = base_sample_meta.get("expected_repos", 0)
        lines.insert(
            2,
            f"_Longitudinal Base Sample: `{base_sample_meta.get('base_sample_id', 'base_sample')}` "
            f"(`N={expected_n}`, `sha256={sha_short}`)._",
        )

    report_text = "\n".join(lines)
    svg_paths = [
        lang_stem.with_suffix(".svg"),
        pkg_stem.with_suffix(".svg"),
        bot_stem.with_suffix(".svg"),
        ret_stem.with_suffix(".svg"),
    ]
    for svg_path in svg_paths:
        _ = ET.fromstring(svg_path.read_text(encoding="utf-8"))

    resolved_out.mkdir(parents=True, exist_ok=True)
    report_path = resolved_out / f"wrapped_{year}.md"
    _ = report_path.write_text(report_text, encoding="utf-8")
    return report_path, svg_paths


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for the year-end Wrapped report."""
    parser = argparse.ArgumentParser(description="Generate year-end Software Entropy Wrapped report and charts.")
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
    return parser.parse_args(argv)


def main() -> int:
    """Run year-end Wrapped generator CLI."""
    args = parse_args()
    base_sample = freeze_base_sample.resolve_base_sample_path(
        cast(str | None, args.base_sample),
        default_if_exists=True,
    )
    try:
        report_path, svgs = generate_theseus_wrapped(
            warehouse_dir=cast(Path, args.warehouse_dir),
            output_dir=cast(Path | None, args.output_dir),
            year=cast(int, args.year),
            base_sample_path=base_sample,
        )
    except (FileNotFoundError, ValueError, duckdb.Error) as error:
        print(f"[FAIL] Wrapped generation failed: {error}", file=sys.stderr)
        return 1

    print(f"[OK]   Wrote {report_path} with {len(svgs)} SWD charts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

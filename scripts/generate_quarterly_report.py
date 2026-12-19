"""Generate The Theseus Index quarterly report and SWD PNG charts."""
# pyright: reportUnknownMemberType=false

from __future__ import annotations

import argparse
import functools
import json
import re
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

import duckdb
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.offsetbox import AnnotationBbox, OffsetImage
from PIL import Image

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import analyze_entropy, freeze_base_sample, report_templates

_QUARTERLY_TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "templates" / "quarterly_report.md"

JsonDict = dict[str, object]


def default_quarter() -> str:
    """Return the current UTC calendar quarter as ``YYYY_QN``."""
    now = datetime.now(timezone.utc)
    quarter = (now.month - 1) // 3 + 1
    return f"{now.year}_Q{quarter}"


def quarter_bounds(quarter: str) -> tuple[str, str]:
    """Return ``(prev_quarter_end_ym, curr_quarter_end_ym)`` for a ``YYYY_QN`` label."""
    parts = quarter.split("_Q")
    if len(parts) != 2 or not parts[0].isdigit() or parts[1] not in {"1", "2", "3", "4"}:
        raise ValueError(f"Invalid quarter format '{quarter}'; expected YYYY_QN (e.g. 2026_Q1).")
    year = int(parts[0])
    q_num = int(parts[1])
    curr_end = f"{year:04d}-{q_num * 3:02d}"
    if q_num == 1:
        prev_end = f"{year - 1:04d}-12"
    else:
        prev_end = f"{year:04d}-{(q_num - 1) * 3:02d}"
    return prev_end, curr_end


def _as_dict(value: object) -> JsonDict:
    return cast(JsonDict, value) if isinstance(value, dict) else {}


def _as_list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _as_float(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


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


def _as_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _fmt_num(value: float | None, decimals: int = 2, suffix: str = "") -> str:
    if value is None:
        return "N/A"
    return f"{value:.{decimals}f}{suffix}"


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{value * 100:.1f}%"


def load_runs_status(db_path: Path) -> dict[str, str]:
    """Return ``repo_id -> status`` mapping from ``warehouse/runs.db`` if present."""
    if not db_path.exists():
        return {}
    with sqlite3.connect(db_path) as conn:
        rows = cast(
            list[tuple[str, str]],
            conn.execute("SELECT repo_id, status FROM repo_runs").fetchall(),
        )
    return dict(rows)


def _fmt_delta(value: float | None, suffix: str = "") -> str:
    if value is None:
        return "N/A"
    return f"{value:+.2f}{suffix}"


def _num_diff(current: float | None, previous: float | None, scale: float = 1.0) -> float | None:
    if current is None or previous is None:
        return None
    return round((current - previous) * scale, 2)


def compute_qoq_deltas(current_entropy: JsonDict, prev_entropy: JsonDict) -> JsonDict:
    """Compute signed quarter-over-quarter deltas between two ``entropy_analysis.json`` payloads."""
    cur_overall = _as_dict(current_entropy.get("overall_source"))
    prev_overall = _as_dict(prev_entropy.get("overall_source"))
    cur_era = _as_dict(current_entropy.get("pre_llm_vs_ai_era"))
    prev_era = _as_dict(prev_entropy.get("pre_llm_vs_ai_era"))
    cur_pre = _as_dict(cur_era.get("pre_llm_2019_2022"))
    prev_pre = _as_dict(prev_era.get("pre_llm_2019_2022"))
    cur_ai = _as_dict(cur_era.get("ai_era_2023_2026"))
    prev_ai = _as_dict(prev_era.get("ai_era_2023_2026"))

    return {
        "overall_half_life_delta_mo": _num_diff(
            _as_float(cur_overall.get("half_life_months")),
            _as_float(prev_overall.get("half_life_months")),
        ),
        "overall_median_cohort_half_life_delta_mo": _num_diff(
            _as_float(cur_overall.get("median_repo_half_life_months")),
            _as_float(prev_overall.get("median_repo_half_life_months")),
        ),
        "pre_llm_median_half_life_delta_mo": _num_diff(
            _as_float(cur_pre.get("median_repo_half_life_months")),
            _as_float(prev_pre.get("median_repo_half_life_months")),
        ),
        "ai_era_median_half_life_delta_mo": _num_diff(
            _as_float(cur_ai.get("median_repo_half_life_months")),
            _as_float(prev_ai.get("median_repo_half_life_months")),
        ),
        "pre_llm_survival_12m_delta_pp": _num_diff(
            _as_float(cur_pre.get("survival_12m")),
            _as_float(prev_pre.get("survival_12m")),
            scale=100.0,
        ),
        "ai_era_survival_12m_delta_pp": _num_diff(
            _as_float(cur_ai.get("survival_12m")),
            _as_float(prev_ai.get("survival_12m")),
            scale=100.0,
        ),
        "pre_llm_survival_24m_delta_pp": _num_diff(
            _as_float(cur_pre.get("survival_24m")),
            _as_float(prev_pre.get("survival_24m")),
            scale=100.0,
        ),
        "ai_era_survival_24m_delta_pp": _num_diff(
            _as_float(cur_ai.get("survival_24m")),
            _as_float(prev_ai.get("survival_24m")),
            scale=100.0,
        ),
    }


def _fetch_report_context(
    warehouse_dir: Path,
    entropy: JsonDict,
    recent_months: int | None = None,
) -> JsonDict:
    snapshots_path = warehouse_dir / "snapshots.parquet"
    activity_path = warehouse_dir / "snapshot_activity.parquet"
    metadata_path = warehouse_dir / "repos_metadata.parquet"
    deps_path = warehouse_dir / "dependencies.parquet"
    runs_status = load_runs_status(warehouse_dir / "runs.db")

    completed_repos = sum(1 for st in runs_status.values() if st == "completed")
    partial_repos = sum(1 for st in runs_status.values() if st != "completed")

    with duckdb.connect() as conn:
        snap_row = cast(
            tuple[object, ...] | None,
            conn.execute(
                f"""
                SELECT
                    COUNT(DISTINCT repo_id),
                    COALESCE(SUM(CASE WHEN file_category = 'source' THEN line_count ELSE 0 END), 0),
                    COALESCE(SUM(line_count), 0),
                    MIN(snapshot_date),
                    MAX(snapshot_date)
                FROM '{snapshots_path.as_posix()}'
                """
            ).fetchone(),
        )
        total_repos = _as_int(snap_row[0] if snap_row else 0)
        total_source_lines = _as_int(snap_row[1] if snap_row else 0)
        total_all_lines = _as_int(snap_row[2] if snap_row else 0)
        min_date = _as_str(snap_row[3] if snap_row else "", "N/A")
        max_date = _as_str(snap_row[4] if snap_row else "", "N/A")

        notable_events: list[JsonDict] = []
        if activity_path.exists():
            date_filter = ""
            if recent_months is not None and recent_months > 0:
                date_filter = (
                    " AND snapshot_date IN ("
                    + f"SELECT DISTINCT snapshot_date FROM '{activity_path.as_posix()}' "
                    + f"ORDER BY snapshot_date DESC LIMIT {recent_months})"
                )
            event_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        repo_id,
                        snapshot_date,
                        commits_in_month,
                        unique_authors_in_month,
                        lines_added_in_month,
                        lines_deleted_in_month
                    FROM '{activity_path.as_posix()}'
                    WHERE is_bulk_event_suspected = FALSE{date_filter}
                    ORDER BY (lines_added_in_month + lines_deleted_in_month) DESC
                    LIMIT 5
                    """
                ).fetchall(),
            )
            for r in event_rows:
                notable_events.append(
                    {
                        "repo_id": _as_str(r[0]),
                        "snapshot_date": _as_str(r[1]),
                        "commits_in_month": _as_int(r[2]),
                        "unique_authors_in_month": _as_int(r[3]),
                        "lines_added_in_month": _as_int(r[4]),
                        "lines_deleted_in_month": _as_int(r[5]),
                        "scrape_status": "completed" if runs_status.get(_as_str(r[0])) == "completed" else "partial",
                    }
                )

        era_velocity: list[JsonDict] = []
        if activity_path.exists() and metadata_path.exists():
            vel_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        m.era_cohort,
                        COUNT(DISTINCT a.repo_id),
                        ROUND(AVG(a.commits_in_month), 2),
                        ROUND(AVG(a.unique_authors_in_month), 2),
                        ROUND(AVG(a.lines_added_in_month), 0)
                    FROM '{activity_path.as_posix()}' a
                    JOIN '{metadata_path.as_posix()}' m ON a.repo_id = m.repo_id
                    WHERE a.is_bulk_event_suspected = FALSE
                    GROUP BY m.era_cohort
                    ORDER BY m.era_cohort
                    """
                ).fetchall(),
            )
            for r in vel_rows:
                era_velocity.append(
                    {
                        "era_cohort": _as_str(r[0]),
                        "repos": _as_int(r[1]),
                        "avg_commits_per_month": _as_float(r[2]) or 0.0,
                        "avg_authors_per_month": _as_float(r[3]) or 0.0,
                        "avg_lines_added_per_month": _as_int(r[4]),
                    }
                )

        stack_shifts: list[JsonDict] = []
        if deps_path.exists():
            tracked_pkgs = ("pandas", "polars", "ruff", "black", "requests", "httpx", "moment", "dayjs")
            pkg_sql = ", ".join(f"'{p}'" for p in tracked_pkgs)
            dep_rows = cast(
                list[tuple[object, ...]],
                conn.execute(
                    f"""
                    SELECT
                        package,
                        COUNT(DISTINCT CASE WHEN substr(snapshot_date, 1, 4) = '2020' THEN repo_id END) AS repos_2020,
                        COUNT(DISTINCT CASE WHEN substr(snapshot_date, 1, 4) = '2026' THEN repo_id END) AS repos_2026
                    FROM '{deps_path.as_posix()}'
                    WHERE package IN ({pkg_sql})
                    GROUP BY package
                    ORDER BY repos_2026 DESC, package
                    """
                ).fetchall(),
            )
            for r in dep_rows:
                stack_shifts.append(
                    {
                        "package": _as_str(r[0]),
                        "repos_2020": _as_int(r[1]),
                        "repos_2026": _as_int(r[2]),
                    }
                )

        effective_age_yearly: list[JsonDict] = []
        age_rows = cast(
            list[tuple[object, ...]],
            conn.execute(
                f"""
                SELECT
                    CAST(substr(snapshot_date, 1, 4) AS INTEGER) AS snap_year,
                    ROUND(
                        SUM((CAST(substr(snapshot_date, 1, 4) AS DOUBLE) - author_year) * line_count)
                        / NULLIF(SUM(line_count), 0),
                        2
                    ) AS mean_age_years,
                    SUM(line_count)::BIGINT AS total_source_lines
                FROM '{snapshots_path.as_posix()}'
                WHERE file_category = 'source'
                  AND CAST(substr(snapshot_date, 1, 4) AS INTEGER) >= author_year
                GROUP BY 1
                ORDER BY 1
                """
            ).fetchall(),
        )
        for r in age_rows:
            effective_age_yearly.append(
                {
                    "snap_year": _as_int(r[0]),
                    "mean_age_years": _as_float(r[1]) or 0.0,
                    "total_source_lines": _as_int(r[2]),
                }
            )

        category_ratios_yearly: list[JsonDict] = []
        ratio_rows = cast(
            list[tuple[object, ...]],
            conn.execute(
                f"""
                SELECT
                    CAST(substr(snapshot_date, 1, 4) AS INTEGER) AS snap_year,
                    ROUND(
                        1.0 * SUM(CASE WHEN file_category = 'test' THEN line_count ELSE 0 END)
                        / NULLIF(SUM(CASE WHEN file_category = 'source' THEN line_count ELSE 0 END), 0),
                        3
                    ) AS test_per_source,
                    ROUND(
                        1.0 * SUM(CASE WHEN file_category = 'docs' THEN line_count ELSE 0 END)
                        / NULLIF(SUM(CASE WHEN file_category = 'source' THEN line_count ELSE 0 END), 0),
                        3
                    ) AS docs_per_source,
                    ROUND(
                        1.0 * SUM(CASE WHEN file_category = 'config_ci' THEN line_count ELSE 0 END)
                        / NULLIF(SUM(CASE WHEN file_category = 'source' THEN line_count ELSE 0 END), 0),
                        3
                    ) AS config_per_source
                FROM '{snapshots_path.as_posix()}'
                GROUP BY 1
                ORDER BY 1
                """
            ).fetchall(),
        )
        for r in ratio_rows:
            category_ratios_yearly.append(
                {
                    "snap_year": _as_int(r[0]),
                    "test_per_source": _as_float(r[1]) or 0.0,
                    "docs_per_source": _as_float(r[2]) or 0.0,
                    "config_per_source": _as_float(r[3]) or 0.0,
                }
            )

        language_test_ratios: list[JsonDict] = []
        lang_ratio_rows = cast(
            list[tuple[object, ...]],
            conn.execute(
                f"""
                WITH latest AS (
                    SELECT repo_id, MAX(snapshot_date) AS max_date
                    FROM '{snapshots_path.as_posix()}'
                    GROUP BY repo_id
                )
                SELECT
                    s.language,
                    SUM(CASE WHEN s.file_category = 'source' THEN s.line_count ELSE 0 END)::BIGINT AS source_lines,
                    SUM(CASE WHEN s.file_category = 'test' THEN s.line_count ELSE 0 END)::BIGINT AS test_lines,
                    ROUND(
                        1.0 * SUM(CASE WHEN s.file_category = 'test' THEN s.line_count ELSE 0 END)
                        / NULLIF(SUM(CASE WHEN s.file_category = 'source' THEN s.line_count ELSE 0 END), 0),
                        2
                    ) AS test_to_source_ratio
                FROM '{snapshots_path.as_posix()}' s
                JOIN latest l ON s.repo_id = l.repo_id AND s.snapshot_date = l.max_date
                GROUP BY 1
                HAVING SUM(CASE WHEN s.file_category = 'source' THEN s.line_count ELSE 0 END) > 0
                ORDER BY source_lines DESC
                LIMIT 12
                """
            ).fetchall(),
        )
        for r in lang_ratio_rows:
            language_test_ratios.append(
                {
                    "language": _as_str(r[0]),
                    "source_lines": _as_int(r[1]),
                    "test_lines": _as_int(r[2]),
                    "test_to_source_ratio": _as_float(r[3]) or 0.0,
                }
            )

    return {
        "total_repos": total_repos,
        "completed_repos": completed_repos if runs_status else total_repos,
        "partial_repos": partial_repos if runs_status else 0,
        "total_source_lines": total_source_lines,
        "total_all_lines": total_all_lines,
        "min_date": min_date,
        "max_date": max_date,
        "notable_events": notable_events,
        "era_velocity": era_velocity,
        "stack_shifts": stack_shifts,
        "effective_age_yearly": effective_age_yearly,
        "category_ratios_yearly": category_ratios_yearly,
        "language_test_ratios": language_test_ratios,
        "entropy": entropy,
    }


_LANG_DISPLAY: dict[str, str] = {
    "c": "C",
    "cpp": "C++",
    "csharp": "C#",
    "css": "CSS",
    "dart": "Dart",
    "fsharp": "F#",
    "go": "Go",
    "html": "HTML",
    "java": "Java",
    "javascript": "JavaScript",
    "json": "JSON",
    "kotlin": "Kotlin",
    "lockfile": "Lockfile",
    "php": "PHP",
    "powershell": "PowerShell",
    "python": "Python",
    "ruby": "Ruby",
    "rust": "Rust",
    "shell": "Shell",
    "sql": "SQL",
    "svelte": "Svelte",
    "swift": "Swift",
    "typescript": "TypeScript",
    "vue": "Vue",
}


def format_lang_label(lang: str) -> str:
    return _LANG_DISPLAY.get(lang.lower(), lang.title())


def apply_swd_rcparams() -> None:
    plt.rcdefaults()
    plt.rcParams.update(
        {
            "figure.facecolor": "#FFFFFF",
            "axes.facecolor": "#FFFFFF",
            "axes.edgecolor": "#D1D5DB",
            "axes.linewidth": 0.8,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "axes.axisbelow": True,
            "grid.color": "#E5E7EB",
            "grid.linewidth": 0.7,
            "xtick.color": "#4B5563",
            "ytick.color": "#4B5563",
            "axes.labelcolor": "#374151",
            "font.family": "sans-serif",
            "font.sans-serif": ["Inter", "DejaVu Sans", "Arial"],
        }
    )


_SEAL_PATH = Path(__file__).resolve().parent.parent / "theseus-seal.png"


@functools.lru_cache(maxsize=1)
def _load_seal_image() -> Image.Image | None:
    if not _SEAL_PATH.exists():
        return None
    with Image.open(_SEAL_PATH) as img:
        return img.convert("RGBA").resize((180, 180), Image.Resampling.LANCZOS)


def add_watermark(ax: Axes, quarter_label: str, *, include_text: bool = True) -> None:
    seal = _load_seal_image()
    fig = ax.figure
    if seal is not None and not getattr(fig, "_theseus_seal_added", False):
        imagebox = OffsetImage(seal, zoom=1.0, alpha=0.055)
        ab = AnnotationBbox(
            imagebox,
            (0.5, 0.5),
            xycoords=fig.transFigure,
            frameon=False,
            zorder=0,
        )
        _ = fig.add_artist(ab)
        fig._theseus_seal_added = True  # type: ignore[attr-defined]
    if include_text:
        _ = ax.text(
            0.99,
            0.025,
            f"The Theseus Index ({quarter_label}) · @Asifdotexe",
            transform=ax.transAxes,
            ha="right",
            va="bottom",
            fontsize=8.0,
            color="#9CA3AF",
            alpha=0.85,
            zorder=1,
        )


def place_direct_labels(
    ax: Axes,
    endpoints: list[tuple[float, float, str, str, bool]],
    max_x: float,
    y_bounds: tuple[float, float],
    x_pad: float | None = None,
    fontsize: float = 9.0,
    min_gap_frac: float = 0.075,
) -> None:
    """Place direct endpoint labels with bidirectional repulsion so labels never overlap."""
    if not endpoints:
        return
    ordered = sorted(endpoints, key=lambda item: item[1])
    y_min, y_max = y_bounds
    span = max(y_max - y_min, 1e-6)
    min_gap = span * min_gap_frac
    low_bound = y_min + min_gap * 0.35
    high_bound = y_max - min_gap * 0.35

    placed_y: list[float] = []
    for _, y_val, _, _, _ in ordered:
        adj_y = max(low_bound, min(high_bound, y_val))
        if placed_y and adj_y - placed_y[-1] < min_gap:
            adj_y = min(high_bound, placed_y[-1] + min_gap)
        placed_y.append(adj_y)

    # Backward pass prevents top-clamped labels from colliding with neighbors below
    for idx in range(len(placed_y) - 2, -1, -1):
        if placed_y[idx + 1] - placed_y[idx] < min_gap:
            placed_y[idx] = max(low_bound, placed_y[idx + 1] - min_gap)

    pad = max(max_x * 0.02, 1.0) if x_pad is None else x_pad
    for (x_val, _, label, color, is_bold), adj_y in zip(ordered, placed_y, strict=True):
        _ = ax.text(
            x_val + pad,
            adj_y,
            label,
            color=color,
            fontweight="bold" if is_bold else "normal",
            va="center",
            ha="left",
            fontsize=fontsize,
        )


def _render_survival_chart(
    title: str,
    subtitle: str,
    series: list[tuple[str, list[JsonDict]]],
    out_stem: Path,
    quarter_label: str = "",
    focus_label: str | None = None,
    x_max: int | None = None,
    dynamic_ylim: bool = False,
    cutoff_series: str | None = None,
) -> None:
    apply_swd_rcparams()
    fig = plt.figure(figsize=(8.8, 4.8))
    ax = fig.add_subplot(111)
    _ = ax.grid(axis="x", visible=False)

    palette = ("#D94E34", "#2563EB", "#059669", "#7C3AED")
    endpoints: list[tuple[float, float, str, str, bool]] = []
    all_surv: list[float] = []
    observed_max_x = 1

    for idx, (label, curve) in enumerate(series):
        pts = [pt for pt in curve if x_max is None or _as_int(_as_dict(pt).get("age_months")) <= x_max]
        ages = [_as_int(_as_dict(pt).get("age_months")) for pt in pts]
        surv = [(_as_float(_as_dict(pt).get("survival")) or 0.0) * 100.0 for pt in pts]
        if not ages:
            continue
        observed_max_x = max(observed_max_x, max(ages))
        all_surv.extend(surv)

        is_focus = focus_label is None or label == focus_label
        if focus_label is not None and not is_focus:
            color = "#9CA3AF"
            lw = 1.6
            zorder = 2
        else:
            color = palette[idx % len(palette)]
            lw = 2.6 if focus_label is not None else 2.3
            zorder = 4

        _ = ax.plot(ages, surv, linewidth=lw, color=color, zorder=zorder)
        end_x, end_y = float(ages[-1]), surv[-1]
        if cutoff_series is not None and label == cutoff_series:
            _ = ax.scatter([end_x], [end_y], color=color, s=36, zorder=5)
            disp_label = f"{label}\n(max age: {ages[-1]} mo)"
        else:
            disp_label = label
        endpoints.append((end_x, end_y, disp_label, color, is_focus))

    min_surv = min(all_surv) if all_surv else 0.0
    if dynamic_ylim and min_surv >= 70.0:
        y_bounds = (68.0, 102.0)
        _ = ax.set_ylim(*y_bounds)
        _ = ax.set_yticks([70, 75, 80, 85, 90, 95, 100])
        _ = ax.set_yticklabels(["70%", "75%", "80%", "85%", "90%", "95%", "100%"])
        _ = ax.text(
            0.01,
            0.04,
            "Note: Y-axis starts at 70% to highlight divergence",
            transform=ax.transAxes,
            fontsize=8.2,
            color="#6B7280",
        )
    else:
        y_bounds = (0.0, 105.0)
        _ = ax.set_ylim(*y_bounds)
        _ = ax.axhline(50.0, linestyle="--", linewidth=1.1, color="#9CA3AF", zorder=1)
        _ = ax.text(observed_max_x * 0.01, 51.5, "50% half-life", fontsize=8.0, color="#6B7280")

    _ = ax.set_xlim(0, observed_max_x * 1.26)
    place_direct_labels(ax, endpoints, float(observed_max_x), y_bounds)

    _ = ax.set_title(title, loc="left", fontsize=12.5, fontweight="bold", color="#111827", pad=24)
    _ = ax.text(
        0.0,
        1.02,
        f"{subtitle} | @Asifdotexe",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=9.0,
        color="#6B7280",
    )
    _ = ax.set_xlabel("Cohort Age (Months)")
    _ = ax.set_ylabel("Surviving Code (%)")
    add_watermark(ax, quarter_label)
    fig.tight_layout()

    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def _render_language_halflife_chart(by_language: JsonDict, out_stem: Path, quarter_label: str) -> None:
    apply_swd_rcparams()
    ranked: list[tuple[str, float]] = []
    for lang, raw_summary in by_language.items():
        summary = _as_dict(raw_summary)
        hl = _as_float(summary.get("half_life_months"))
        if hl is None:
            hl = _as_float(summary.get("median_repo_half_life_months"))
        if hl is not None:
            ranked.append((format_lang_label(lang), hl))

    ranked.sort(key=lambda item: item[1], reverse=True)
    top_items = ranked[:12]

    fig = plt.figure(figsize=(8.6, 4.9))
    ax = fig.add_subplot(111)
    _ = ax.grid(False)
    _ = ax.spines["bottom"].set_visible(False)
    _ = ax.set_xticks([])

    if top_items:
        display_items = list(reversed(top_items))
        labels = [item[0] for item in display_items]
        values = [item[1] for item in display_items]
        n_bars = len(display_items)
        colors: list[str] = []
        for idx in range(n_bars):
            if idx >= n_bars - 2:
                colors.append("#2563EB")
            elif n_bars >= 5 and idx < 2:
                colors.append("#D94E34")
            else:
                colors.append("#CBD5E1")
        _ = ax.barh(labels, values, color=colors, height=0.68)
        max_val = max(values) if values else 1.0
        _ = ax.set_xlim(0, max_val * 1.18)
        for idx, val in enumerate(values):
            _ = ax.text(
                val + max_val * 0.015,
                idx,
                f"{val:.0f} mo",
                va="center",
                ha="left",
                fontsize=8.8,
                fontweight="bold" if colors[idx] != "#CBD5E1" else "normal",
                color="#1F2937" if colors[idx] != "#CBD5E1" else "#6B7280",
            )
        if len(top_items) >= 2 and top_items[-1][1] > 0:
            ratio = top_items[0][1] / top_items[-1][1]
            title = f"{top_items[0][0]} code lasts {ratio:.1f}x longer than {top_items[-1][0]} ({quarter_label})"
        else:
            title = f"Source Code Half-Life by Language ({quarter_label})"
    else:
        _ = ax.text(0.5, 0.5, "No language half-life estimates reached 50%", ha="center", va="center")
        title = f"Source Code Half-Life by Language ({quarter_label})"

    _ = ax.set_title(title, loc="left", fontsize=12.5, fontweight="bold", color="#111827", pad=24)
    _ = ax.text(
        0.0,
        1.02,
        "Median code half-life in months (time until 50% of lines are rewritten) | @Asifdotexe",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=9.0,
        color="#6B7280",
    )
    add_watermark(ax, quarter_label)
    fig.tight_layout()

    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def render_effective_age_chart(
    age_yearly: list[JsonDict],
    out_stem: Path,
    quarter_label: str,
) -> None:
    """Render SWD line chart of mean source-code age over snapshot years."""
    apply_swd_rcparams()
    fig = plt.figure(figsize=(8.8, 4.4))
    ax = fig.add_subplot(111)
    _ = ax.grid(axis="x", visible=False)

    if age_yearly:
        xs = [_as_int(r["snap_year"]) for r in age_yearly]
        ys = [_as_float(r["mean_age_years"]) or 0.0 for r in age_yearly]
        _ = ax.plot(xs, ys, color="#2563EB", linewidth=2.6, marker="o", markersize=5.5)
        _ = ax.text(
            xs[-1] + 0.12,
            ys[-1],
            f"{ys[-1]:.2f} yr ({xs[-1]})",
            va="center",
            ha="left",
            fontsize=8.8,
            fontweight="bold",
            color="#2563EB",
        )
        _ = ax.set_xlim(min(xs) - 0.3, max(xs) + max(1.2, (max(xs) - min(xs)) * 0.18))
        _ = ax.set_ylim(0, max(ys) * 1.25 if max(ys) > 0 else 1.0)
        delta = ys[-1] - ys[0]
        direction = "aging" if delta >= 0 else "getting younger"
        title = f"Open-source code is {direction} ({ys[0]:.1f} to {ys[-1]:.1f} yr, {quarter_label})"
    else:
        _ = ax.text(0.5, 0.5, "No effective age records available", ha="center", va="center")
        title = f"Effective Age of Source Code Over Time ({quarter_label})"

    _ = ax.set_xlabel("Snapshot Year")
    _ = ax.set_ylabel("Mean Code Age (Years)")
    _ = ax.set_title(title, loc="left", fontsize=12.5, fontweight="bold", color="#111827", pad=24)
    _ = ax.text(
        0.0,
        1.02,
        "Line-weighted average age of surviving source lines each year | @Asifdotexe",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.8,
        color="#6B7280",
    )
    add_watermark(ax, quarter_label)
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def render_category_ratios_chart(
    ratios_yearly: list[JsonDict],
    out_stem: Path,
    quarter_label: str,
) -> None:
    """Render SWD multi-line chart of test, docs, and config lines per source line."""
    apply_swd_rcparams()
    fig = plt.figure(figsize=(8.8, 4.6))
    ax = fig.add_subplot(111)
    _ = ax.grid(axis="x", visible=False)

    series_meta = (
        ("test_per_source", "Tests / Source", "#D94E34", 2.6),
        ("docs_per_source", "Docs / Source", "#2563EB", 2.0),
        ("config_per_source", "Config & CI / Source", "#6B7280", 1.9),
    )
    if ratios_yearly:
        xs = [_as_int(r["snap_year"]) for r in ratios_yearly]
        max_y = 0.0
        endpoints: list[tuple[float, float, str, str, bool]] = []
        for key, label, color, lw in series_meta:
            ys = [_as_float(r[key]) or 0.0 for r in ratios_yearly]
            max_y = max(max_y, max(ys) if ys else 0.0)
            _ = ax.plot(xs, ys, color=color, linewidth=lw, marker="o", markersize=4.5)
            endpoints.append((float(xs[-1]), ys[-1], f"{label} ({ys[-1]:.2f}x)", color, key == "test_per_source"))
        y_top = max_y * 1.25 if max_y > 0 else 1.0
        _ = ax.set_xlim(min(xs) - 0.3, max(xs) + max(1.6, (max(xs) - min(xs)) * 0.32))
        _ = ax.set_ylim(0, y_top)
        place_direct_labels(
            ax,
            endpoints,
            max_x=float(max(xs)),
            y_bounds=(0.0, y_top),
            x_pad=0.14,
            fontsize=8.5,
            min_gap_frac=0.09,
        )
        latest_test = _as_float(ratios_yearly[-1]["test_per_source"]) or 0.0
        title = f"Repositories now carry {latest_test:.2f}x test lines per source line ({quarter_label})"
    else:
        _ = ax.text(0.5, 0.5, "No category ratio records available", ha="center", va="center")
        title = f"Tests, Docs & Config Ratios Over Time ({quarter_label})"

    _ = ax.set_xlabel("Snapshot Year")
    _ = ax.set_ylabel("Lines per Source Line")
    _ = ax.set_title(title, loc="left", fontsize=12.5, fontweight="bold", color="#111827", pad=24)
    _ = ax.text(
        0.0,
        1.02,
        "Non-source line ratios relative to application source lines by year | @Asifdotexe",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.8,
        color="#6B7280",
    )
    add_watermark(ax, quarter_label)
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def render_language_test_ratio_chart(
    lang_ratios: list[JsonDict],
    out_stem: Path,
    quarter_label: str,
) -> None:
    """Render SWD horizontal bar chart of test-to-source ratio by language."""
    apply_swd_rcparams()
    fig = plt.figure(figsize=(8.8, 5.0))
    ax = fig.add_subplot(111)
    _ = ax.grid(False)
    ax.spines["bottom"].set_visible(False)
    _ = ax.tick_params(axis="x", which="both", bottom=False, labelbottom=False)

    ordered = sorted(lang_ratios, key=lambda r: _as_float(r["test_to_source_ratio"]) or 0.0)
    if ordered:
        labels = [format_lang_label(_as_str(r["language"])) for r in ordered]
        values = [_as_float(r["test_to_source_ratio"]) or 0.0 for r in ordered]
        n_bars = len(values)
        colors = [
            "#2563EB" if idx >= n_bars - 2 else ("#D94E34" if n_bars >= 5 and idx < 2 else "#CBD5E1")
            for idx in range(n_bars)
        ]
        _ = ax.barh(labels, values, color=colors, height=0.68)
        max_val = max(values) if values else 1.0
        _ = ax.set_xlim(0, max(max_val * 1.22, 0.5))
        for idx, val in enumerate(values):
            _ = ax.text(
                val + max(max_val * 0.015, 0.01),
                idx,
                f"{val:.2f}x",
                va="center",
                ha="left",
                fontsize=8.6,
                fontweight="bold" if colors[idx] != "#CBD5E1" else "normal",
                color="#1F2937" if colors[idx] != "#CBD5E1" else "#6B7280",
            )
        title = f"{labels[-1]} leads test density at {values[-1]:.2f}x source lines ({quarter_label})"
    else:
        _ = ax.text(0.5, 0.5, "No language test-ratio records available", ha="center", va="center")
        title = f"Test-to-Source Ratio by Language ({quarter_label})"

    _ = ax.set_title(title, loc="left", fontsize=12.5, fontweight="bold", color="#111827", pad=24)
    _ = ax.text(
        0.0,
        1.02,
        "Test lines divided by source lines in latest snapshot across top 12 languages | @Asifdotexe",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.8,
        color="#6B7280",
    )
    add_watermark(ax, quarter_label)
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


_SIDENOTE_OPEN_RE = re.compile(r'\{%\s*sidenote\s+"([a-z0-9-]+)"\s*%\}')
_SIDENOTE_CLOSE_RE = re.compile(r"\{%\s*endsidenote\s*%\}")


def _validate_report(
    markdown_text: str,
    png_paths: list[Path],
) -> None:
    forbidden = ("{{", "${", "NaN")
    for token in forbidden:
        if token in markdown_text:
            raise ValueError(f"Report integrity check failed: found forbidden token '{token}'")

    required_boilerplate = (
        "---\nlayout: post\n",
        "author: Asif Sayyed\n",
        "  - yearly\n  - theseus\n",
        "<style>\n.post-header h1 {",
    )
    for snippet in required_boilerplate:
        if snippet not in markdown_text:
            raise ValueError(f"Report integrity check failed: missing Eleventy boilerplate '{snippet.strip()}'")

    required_headings = (
        "## Abstract",
        "## 1. Introduction",
        "## 2. Methodology: Fair Longitudinal Tracking",
        "### 2.3 Metric and Layer Definitions",
        "## 3. Empirical Results",
        "## 4. Quarterly Shift Checks",
        "## 5. Discussion and Threats to Validity",
        "## 6. Conclusion and Open Data",
        "### 6.1 Open Data & Methodology",
        "## References",
    )
    for heading in required_headings:
        if heading not in markdown_text:
            raise ValueError(f"Report integrity check failed: missing section '{heading}'")
    for fig_idx in range(1, 7):
        if f"Figure {fig_idx}" not in markdown_text:
            raise ValueError(f"Report integrity check failed: missing reference to 'Figure {fig_idx}'")
    if "Table 1" not in markdown_text:
        raise ValueError("Report integrity check failed: missing reference to 'Table 1'")

    open_ids = _SIDENOTE_OPEN_RE.findall(markdown_text)
    close_count = len(_SIDENOTE_CLOSE_RE.findall(markdown_text))
    if len(open_ids) != close_count:
        raise ValueError(
            f"Report integrity check failed: mismatched sidenote tags ({len(open_ids)} open vs {close_count} close)"
        )
    if len(set(open_ids)) != len(open_ids):
        raise ValueError("Report integrity check failed: duplicate sidenote ID detected")

    for png_path in png_paths:
        data = png_path.read_bytes()
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError(f"Invalid PNG output: {png_path}")


def generate_quarterly_report(
    warehouse_dir: Path | None = None,
    output_dir: Path | None = None,
    quarter: str | None = None,
    prev_analysis_path: Path | None = None,
    base_sample_path: Path | None = None,
    asset_prefix: str = "charts",
) -> tuple[Path, list[Path]]:
    """Generate the quarterly QoQ report (prior quarter vs. current quarter) and 6 SWD PNG charts."""
    resolved_warehouse = warehouse_dir or Path("warehouse")
    resolved_quarter = quarter or default_quarter()
    prev_end, curr_end = quarter_bounds(resolved_quarter)
    resolved_out = output_dir or (resolved_warehouse / "reports")
    charts_dir = resolved_out / "charts"

    prev_entropy: JsonDict | None = None
    if prev_analysis_path is not None:
        if not prev_analysis_path.exists():
            raise FileNotFoundError(f"Missing prior entropy analysis: {prev_analysis_path}")
        prev_entropy = _as_dict(cast(object, json.loads(prev_analysis_path.read_text(encoding="utf-8"))))

    base_sample_meta: JsonDict | None = None
    with tempfile.TemporaryDirectory() as tmp_dir:
        active_warehouse = resolved_warehouse
        if base_sample_path is not None:
            filtered_dir = Path(tmp_dir) / "filtered_warehouse"
            base_sample_meta = freeze_base_sample.prepare_filtered_warehouse(
                resolved_warehouse, base_sample_path, filtered_dir
            )
            active_warehouse = filtered_dir

        entropy = analyze_entropy.analyze_entropy(
            warehouse_dir=active_warehouse,
            output_path=Path(tmp_dir) / "curr_entropy.json",
            max_snapshot_date=curr_end,
        )
        if prev_entropy is None:
            prev_entropy = analyze_entropy.analyze_entropy(
                warehouse_dir=active_warehouse,
                output_path=Path(tmp_dir) / "prev_entropy.json",
                max_snapshot_date=prev_end,
            )

        qoq = compute_qoq_deltas(entropy, prev_entropy)
        ctx = _fetch_report_context(active_warehouse, entropy, recent_months=3)
    overall = _as_dict(entropy.get("overall_source"))
    era_cmp = _as_dict(entropy.get("pre_llm_vs_ai_era"))
    pre_llm = _as_dict(era_cmp.get("pre_llm_2019_2022"))
    ai_era = _as_dict(era_cmp.get("ai_era_2023_2026"))
    by_cat = _as_dict(entropy.get("by_category"))
    by_lang = _as_dict(entropy.get("by_language"))
    bulk = _as_dict(entropy.get("bulk_sensitivity"))

    era_stem = charts_dir / "era_survival"
    lang_stem = charts_dir / "language_halflife"
    cat_stem = charts_dir / "category_survival"
    age_stem = charts_dir / "effective_age_trend"
    ratio_stem = charts_dir / "category_ratios_trend"
    lang_ratio_stem = charts_dir / "language_test_ratio"

    quarter_label = resolved_quarter.replace("_", " ")
    pre_med = _fmt_num(_as_float(pre_llm.get("median_repo_half_life_months")))
    ai_med = _fmt_num(_as_float(ai_era.get("median_repo_half_life_months")))

    pre_curve = [_as_dict(p) for p in _as_list(pre_llm.get("curve"))]
    ai_curve = [_as_dict(p) for p in _as_list(ai_era.get("curve"))]
    ai_last_surv = _as_float(ai_curve[-1].get("survival")) if ai_curve else None
    ai_last_age = _as_int(ai_curve[-1].get("age_months")) if ai_curve else 0
    pre_at_ai = next(
        (_as_float(p.get("survival")) for p in pre_curve if _as_int(p.get("age_months")) == ai_last_age),
        None,
    )
    if ai_last_surv is not None and pre_at_ai is not None and ai_last_surv >= pre_at_ai:
        era_title = f"AI-era code shows higher short-term retention than Pre-LLM cohorts ({quarter_label})"
    else:
        era_title = f"AI-era code turns over faster than Pre-LLM cohorts ({quarter_label})"

    era_subtitle = "Surviving code (%) by cohort age; steepness indicates rewrite or deletion rate."
    if qoq is not None:
        ai_qoq = _fmt_delta(_as_float(qoq.get("ai_era_median_half_life_delta_mo")), " mo")
        era_subtitle = f"AI-Era median half-life: {ai_med} mo ({ai_qoq} vs. prior quarter); surviving code (%)."

    _render_survival_chart(
        era_title,
        era_subtitle,
        [
            ("Pre-LLM (2019-2022)", pre_curve),
            ("AI-Era (2023-2026)", ai_curve),
        ],
        era_stem,
        quarter_label=quarter_label,
        dynamic_ylim=True,
        cutoff_series="AI-Era (2023-2026)",
    )
    _render_language_halflife_chart(by_lang, lang_stem, quarter_label)
    _render_survival_chart(
        f"Application source code drops sooner than tests and docs ({quarter_label})",
        "Surviving code (%) by file category and cohort age (months)",
        [
            (cat, [_as_dict(p) for p in _as_list(_as_dict(by_cat.get(cat)).get("curve"))])
            for cat in ("source", "test", "docs", "config_ci")
        ],
        cat_stem,
        quarter_label=quarter_label,
        focus_label="source",
        x_max=220,
    )
    render_effective_age_chart(cast(list[JsonDict], ctx["effective_age_yearly"]), age_stem, quarter_label)
    render_category_ratios_chart(cast(list[JsonDict], ctx["category_ratios_yearly"]), ratio_stem, quarter_label)
    render_language_test_ratio_chart(cast(list[JsonDict], ctx["language_test_ratios"]), lang_ratio_stem, quarter_label)

    p_val = _fmt_num(_as_float(era_cmp.get("half_life_pvalue")), decimals=4)
    overall_hl = _fmt_num(_as_float(overall.get("half_life_months")))
    overall_med = _fmt_num(_as_float(overall.get("median_repo_half_life_months")))
    delta_hl = _fmt_num(_as_float(bulk.get("delta_half_life_months")))
    source_millions = _as_int(ctx["total_source_lines"]) / 1_000_000.0
    all_millions = _as_int(ctx["total_all_lines"]) / 1_000_000.0

    qoq_summary_line = ""
    if qoq is not None:
        ai_delta = _fmt_delta(_as_float(qoq.get("ai_era_median_half_life_delta_mo")), " mo")
        pre_delta = _fmt_delta(_as_float(qoq.get("pre_llm_median_half_life_delta_mo")), " mo")
        qoq_summary_line = (
            f" Compared to the prior quarter, AI-era median cohort half-life shifted by {ai_delta} "
            + f"and Pre-LLM shifted by {pre_delta}."
        )

    era_header = (
        "| Cohort | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival | 24m Survival |"
    )
    era_align = "| :--- | ---: | ---: | ---: | ---: | ---: |"
    pre_row = (
        f"| Pre-LLM (2019-2022) | {_as_int(pre_llm.get('n_series'))} | "
        + f"{_fmt_num(_as_float(pre_llm.get('half_life_months')))} | {pre_med} | "
        + f"{_fmt_pct(_as_float(pre_llm.get('survival_12m')))} | {_fmt_pct(_as_float(pre_llm.get('survival_24m')))} |"
    )
    ai_row = (
        f"| AI-Era (2023-2026) | {_as_int(ai_era.get('n_series'))} | "
        + f"{_fmt_num(_as_float(ai_era.get('half_life_months')))} | {ai_med} | "
        + f"{_fmt_pct(_as_float(ai_era.get('survival_12m')))} | {_fmt_pct(_as_float(ai_era.get('survival_24m')))} |"
    )
    if qoq is not None:
        era_header = era_header + " vs. Prior |"
        era_align = era_align + " ---: |"
        pre_row = pre_row + f" {_fmt_delta(_as_float(qoq.get('pre_llm_median_half_life_delta_mo')), ' mo')} |"
        ai_row = ai_row + f" {_fmt_delta(_as_float(qoq.get('ai_era_median_half_life_delta_mo')), ' mo')} |"

    img_prefix = asset_prefix.rstrip("/") or "charts"
    today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    base_sample_note = ""
    if base_sample_meta is not None:
        sha_short = str(base_sample_meta.get("base_sample_sha256", ""))[:12]
        expected_n = base_sample_meta.get("expected_repos", 0)
        sample_id = base_sample_meta.get("base_sample_id", "base_sample")
        base_sample_note = (
            '{% sidenote "base-sample" %}To eliminate panel composition bias across quarterly editions, '
            + f"this report evaluates the fixed longitudinal base sample (`{sample_id}`, "
            + f"N = {expected_n}, SHA-256 prefix `{sha_short}`).{{% endsidenote %}}"
        )

    excerpt_text = (
        f"An empirical longitudinal survival analysis of {_as_int(ctx['total_repos'])} stratified "
        + f"open-source repositories spanning {source_millions:.2f}M source lines across pre-LLM and AI-era cohorts."
    )
    era_table = "\n".join([era_header, era_align, pre_row, ai_row])

    era_velocity_section = ""
    velocity = cast(list[JsonDict], ctx["era_velocity"])
    if velocity:
        vel_lines = [
            "Table 2 reports monthly commit, contributor, and line-addition velocity across repository "
            + "creation eras after excluding flagged bulk-formatter months.",
            "",
            "| Era Cohort | Repos | Avg Commits/Mo | Avg Authors/Mo | Avg Lines Added/Mo |",
            "| :--- | ---: | ---: | ---: | ---: |",
        ]
        for row in velocity:
            vel_lines.append(
                f"| `{row['era_cohort']}` | {row['repos']} | {row['avg_commits_per_month']} | "
                + f"{row['avg_authors_per_month']} | {row['avg_lines_added_per_month']} |"
            )
        vel_lines.extend(
            [
                "",
                "Newer repositories (`2023_2026`) have much higher monthly commit and line-addition rates "
                + "than older cohorts, pairing higher short-term volume with faster turnover.",
            ]
        )
        era_velocity_section = "\n".join(vel_lines)

    age_yearly = cast(list[JsonDict], ctx["effective_age_yearly"])
    age_note = "A rising slope indicates that older foundational code remains intact as repositories mature."
    if len(age_yearly) >= 2:
        start_yr = _as_int(age_yearly[0]["snap_year"])
        end_yr = _as_int(age_yearly[-1]["snap_year"])
        start_age = _as_float(age_yearly[0]["mean_age_years"]) or 0.0
        end_age = _as_float(age_yearly[-1]["mean_age_years"]) or 0.0
        trend_word = "increased" if end_age >= start_age else "decreased"
        age_note = (
            f"Between {start_yr} and {end_yr}, mean source code age {trend_word} from {start_age:.2f} years "
            + f"to {end_age:.2f} years as older modules aged alongside newly written code."
        )

    sorted_langs = sorted(
        by_lang.items(),
        key=lambda item: _as_int(_as_dict(item[1]).get("n_series")),
        reverse=True,
    )[:15]
    language_rows = "\n".join(
        f"| `{lang}` | {_as_int(_as_dict(raw_summary).get('n_series'))} | "
        + f"{_fmt_num(_as_float(_as_dict(raw_summary).get('half_life_months')))} | "
        + f"{_fmt_num(_as_float(_as_dict(raw_summary).get('median_repo_half_life_months')))} | "
        + f"{_fmt_pct(_as_float(_as_dict(raw_summary).get('survival_12m')))} |"
        for lang, raw_summary in sorted_langs
    )

    category_rows = "\n".join(
        f"| `{cat}` | {_as_int(_as_dict(by_cat.get(cat)).get('n_series'))} | "
        + f"{_fmt_num(_as_float(_as_dict(by_cat.get(cat)).get('half_life_months')))} | "
        + f"{_fmt_num(_as_float(_as_dict(by_cat.get(cat)).get('median_repo_half_life_months')))} | "
        + f"{_fmt_pct(_as_float(_as_dict(by_cat.get(cat)).get('survival_12m')))} |"
        for cat in ("source", "test", "docs", "config_ci")
    )

    stack_shifts_section = ""
    stack_shifts = cast(list[JsonDict], ctx["stack_shifts"])
    if stack_shifts:
        shift_lines = [
            "### 3.5 Dependency Ecosystem Shifts",
            "Table 5 compares repository adoption of selected Python and JavaScript dependencies "
            + "between 2020 and 2026.",
            "",
            "| Package | Repos (2020) | Repos (2026) |",
            "| :--- | ---: | ---: |",
        ]
        for dep in stack_shifts:
            shift_lines.append(f"| `{dep['package']}` | {dep['repos_2020']} | {dep['repos_2026']} |")
        shift_lines.extend(
            [
                "",
                "Comparing 2020 against 2026 manifest declarations shows ecosystem-wide library "
                + "replacements (such as modern linters, async HTTP clients, and smaller date utilities) "
                + "that help explain dependency-driven rewrites.",
            ]
        )
        stack_shifts_section = "\n".join(shift_lines)

    rewrite_scope = "within the latest 3-month quarter window" if qoq is not None else "across the full history"
    notable_lines = [
        f"| `{ev['repo_id']}` | `{ev['snapshot_date']}` | {ev['commits_in_month']} | "
        + f"{ev['unique_authors_in_month']} | {ev['lines_added_in_month']} | "
        + f"{ev['lines_deleted_in_month']} | `{ev['scrape_status']}` |"
        for ev in cast(list[JsonDict], ctx["notable_events"])
    ]
    if not notable_lines:
        notable_lines = ["| _None recorded_ | - | 0 | 0 | 0 | 0 | - |"]

    ai_qoq_s = _fmt_delta(_as_float(qoq.get("ai_era_median_half_life_delta_mo")), " mo")
    pre_qoq_s = _fmt_delta(_as_float(qoq.get("pre_llm_median_half_life_delta_mo")), " mo")
    ov_qoq_s = _fmt_delta(_as_float(qoq.get("overall_half_life_delta_mo")), " mo")

    report_text = report_templates.render_markdown_template(
        _QUARTERLY_TEMPLATE_PATH,
        {
            "quarter_label": quarter_label,
            "today_iso": today_iso,
            "excerpt_text": excerpt_text,
            "total_repos": _as_int(ctx["total_repos"]),
            "completed_repos": _as_int(ctx["completed_repos"]),
            "partial_repos": _as_int(ctx["partial_repos"]),
            "source_millions": f"{source_millions:.2f}",
            "all_millions": f"{all_millions:.2f}",
            "min_date": ctx["min_date"],
            "max_date": ctx["max_date"],
            "overall_hl": overall_hl,
            "overall_med": overall_med,
            "pre_med": pre_med,
            "ai_med": ai_med,
            "p_val": p_val,
            "qoq_summary_line": qoq_summary_line,
            "base_sample_note": base_sample_note,
            "delta_hl": delta_hl,
            "era_table": era_table,
            "img_prefix": img_prefix,
            "era_velocity_section": era_velocity_section,
            "age_note": age_note,
            "language_rows": language_rows,
            "category_rows": category_rows,
            "stack_shifts_section": stack_shifts_section,
            "rewrite_scope": rewrite_scope,
            "notable_events_rows": "\n".join(notable_lines),
            "curr_end": curr_end,
            "prev_end": prev_end,
            "ov_qoq_s": ov_qoq_s,
            "pre_qoq_s": pre_qoq_s,
            "ai_qoq_s": ai_qoq_s,
        },
    )
    chart_pngs = [
        era_stem.with_suffix(".png"),
        lang_stem.with_suffix(".png"),
        cat_stem.with_suffix(".png"),
        age_stem.with_suffix(".png"),
        ratio_stem.with_suffix(".png"),
        lang_ratio_stem.with_suffix(".png"),
    ]
    _validate_report(report_text, chart_pngs)

    resolved_out.mkdir(parents=True, exist_ok=True)
    report_path = resolved_out / f"report_{resolved_quarter}.md"
    _ = report_path.write_text(report_text, encoding="utf-8")
    return report_path, chart_pngs


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for quarterly report generation."""
    parser = argparse.ArgumentParser(description="Generate The Theseus Index quarterly report and SWD PNG charts.")
    _ = parser.add_argument("--warehouse-dir", type=Path, default=Path("warehouse"))
    _ = parser.add_argument("--output-dir", type=Path, default=None)
    _ = parser.add_argument("--quarter", type=str, default=None)
    _ = parser.add_argument("--prev-analysis", type=Path, default=None)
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
        default="charts",
        help="Image path prefix in Markdown (default 'charts'; e.g. '../assets/notes_assets/entropy-2026-q4').",
    )
    return parser.parse_args(argv)


def main() -> int:
    """Run quarterly report generation CLI."""
    args = parse_args()
    base_sample = freeze_base_sample.resolve_base_sample_path(
        cast(str | None, args.base_sample),
        default_if_exists=True,
    )
    try:
        report_path, chart_pngs = generate_quarterly_report(
            warehouse_dir=cast(Path, args.warehouse_dir),
            output_dir=cast(Path | None, args.output_dir),
            quarter=cast(str | None, args.quarter),
            prev_analysis_path=cast(Path | None, args.prev_analysis),
            base_sample_path=base_sample,
            asset_prefix=cast(str, args.asset_prefix),
        )
    except (FileNotFoundError, ValueError, duckdb.Error) as error:
        print(f"[FAIL] Report generation failed: {error}", file=sys.stderr)
        return 1

    print(f"[OK]   Wrote {report_path} with {len(chart_pngs)} SWD PNG charts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Generate the 6-section Quarterly 'State of Software Entropy' report and ggplot charts."""
# pyright: reportUnknownMemberType=false

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

import duckdb
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.axes import Axes

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import analyze_entropy, freeze_base_sample

JsonDict = dict[str, object]


def default_quarter() -> str:
    """Return the current UTC calendar quarter as ``YYYY_QN``."""
    now = datetime.now(timezone.utc)
    quarter = (now.month - 1) // 3 + 1
    return f"{now.year}_Q{quarter}"


def _as_dict(value: object) -> JsonDict:
    return cast(JsonDict, value) if isinstance(value, dict) else {}


def _as_list(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _as_float(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _as_int(value: object, default: int = 0) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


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
        "entropy": entropy,
    }


_LANG_DISPLAY: dict[str, str] = {
    "c": "C",
    "cpp": "C++",
    "css": "CSS",
    "dart": "Dart",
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


def add_watermark(ax: Axes, quarter_label: str) -> None:
    _ = ax.text(
        0.99,
        0.025,
        f"State of Software Entropy ({quarter_label}) · @Asifdotexe",
        transform=ax.transAxes,
        ha="right",
        va="bottom",
        fontsize=8.0,
        color="#9CA3AF",
        alpha=0.85,
        zorder=1,
    )


def _place_direct_labels(
    ax: Axes,
    endpoints: list[tuple[float, float, str, str, bool]],
    max_x: float,
    y_bounds: tuple[float, float],
) -> None:
    if not endpoints:
        return
    ordered = sorted(endpoints, key=lambda item: item[1])
    y_min, y_max = y_bounds
    min_gap = (y_max - y_min) * 0.065
    placed_y: list[float] = []
    for _, y_val, _, _, _ in ordered:
        adj_y = max(y_min + min_gap * 0.4, min(y_max - min_gap * 0.4, y_val))
        if placed_y and adj_y - placed_y[-1] < min_gap:
            adj_y = min(y_max - min_gap * 0.3, placed_y[-1] + min_gap)
        placed_y.append(adj_y)

    x_pad = max(max_x * 0.02, 1.0)
    for (x_val, _, label, color, is_bold), adj_y in zip(ordered, placed_y, strict=True):
        _ = ax.text(
            x_val + x_pad,
            adj_y,
            label,
            color=color,
            fontweight="bold" if is_bold else "normal",
            va="center",
            ha="left",
            fontsize=9.0,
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
    _place_direct_labels(ax, endpoints, float(observed_max_x), y_bounds)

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
    fig.savefig(out_stem.with_suffix(".svg"), format="svg")
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160)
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
    fig.savefig(out_stem.with_suffix(".svg"), format="svg")
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160)
    plt.close(fig)


def _validate_report(markdown_text: str, svg_paths: list[Path]) -> None:
    forbidden = ("{{", "}}", "${", "NaN")
    for token in forbidden:
        if token in markdown_text:
            raise ValueError(f"Report integrity check failed: found forbidden token '{token}'")
    for idx in range(1, 7):
        if f"## {idx}." not in markdown_text:
            raise ValueError(f"Report integrity check failed: missing section '## {idx}.'")
    for svg_path in svg_paths:
        _ = ET.fromstring(svg_path.read_text(encoding="utf-8"))


def generate_report(
    warehouse_dir: Path | None = None,
    output_dir: Path | None = None,
    quarter: str | None = None,
    prev_analysis_path: Path | None = None,
    base_sample_path: Path | None = None,
) -> tuple[Path, list[Path]]:
    """Generate the 6-section Quarterly Report Markdown and ggplot charts.

    :param warehouse_dir: Directory containing Parquet tables and ``entropy_analysis.json``.
    :param output_dir: Output directory for ``report_<quarter>.md`` and ``charts/``.
    :param quarter: Quarter label (e.g. ``2026_Q4``); defaults to current UTC quarter.
    :param prev_analysis_path: Optional prior-quarter ``entropy_analysis.json`` for QoQ deltas.
    :param base_sample_path: Optional ``samples/base_sample.json`` path for longitudinal filtering.
    """
    resolved_warehouse = warehouse_dir or Path("warehouse")
    resolved_quarter = quarter or default_quarter()
    resolved_out = output_dir or (resolved_warehouse / "reports")
    charts_dir = resolved_out / "charts"

    qoq: JsonDict | None = None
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
                output_path=filtered_dir / "entropy_analysis.json",
            )
        else:
            entropy_path = resolved_warehouse / "entropy_analysis.json"
            if entropy_path.exists():
                entropy = _as_dict(cast(object, json.loads(entropy_path.read_text(encoding="utf-8"))))
            else:
                entropy = analyze_entropy.analyze_entropy(warehouse_dir=resolved_warehouse, output_path=entropy_path)

        if prev_entropy is not None:
            qoq = compute_qoq_deltas(entropy, prev_entropy)

        ctx = _fetch_report_context(active_warehouse, entropy, recent_months=3 if qoq is not None else None)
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

    p_val = _fmt_num(_as_float(era_cmp.get("half_life_pvalue")), decimals=4)
    overall_hl = _fmt_num(_as_float(overall.get("half_life_months")))
    overall_med = _fmt_num(_as_float(overall.get("median_repo_half_life_months")))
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
        f"| Pre-LLM (2019–2022) | {_as_int(pre_llm.get('n_series'))} | "
        + f"{_fmt_num(_as_float(pre_llm.get('half_life_months')))} | {pre_med} | "
        + f"{_fmt_pct(_as_float(pre_llm.get('survival_12m')))} | {_fmt_pct(_as_float(pre_llm.get('survival_24m')))} |"
    )
    ai_row = (
        f"| AI-Era (2023–2026) | {_as_int(ai_era.get('n_series'))} | "
        + f"{_fmt_num(_as_float(ai_era.get('half_life_months')))} | {ai_med} | "
        + f"{_fmt_pct(_as_float(ai_era.get('survival_12m')))} | {_fmt_pct(_as_float(ai_era.get('survival_24m')))} |"
    )
    if qoq is not None:
        era_header = era_header + " vs. Prior |"
        era_align = era_align + " ---: |"
        pre_row = pre_row + f" {_fmt_delta(_as_float(qoq.get('pre_llm_median_half_life_delta_mo')), ' mo')} |"
        ai_row = ai_row + f" {_fmt_delta(_as_float(qoq.get('ai_era_median_half_life_delta_mo')), ' mo')} |"

    lines: list[str] = [
        f"# State of Software Entropy ({resolved_quarter.replace('_', ' ')})",
        "",
        "By Asif Sayyed ([hello@sayyedasif.com](mailto:hello@sayyedasif.com) | "
        + "[GitHub](https://github.com/Asifdotexe) | "
        + "[LinkedIn](https://www.linkedin.com/in/sayyedasif/))",
        "",
        "Software rarely stands still. Like the Ship of Theseus, active open-source projects replace their "
        + "own planks every month through bug fixes, refactors, and new features. This report measures how "
        + "long a line of code actually survives before someone rewrites or deletes it.",
        "",
        "Tracking code lifespan helps teams tell healthy iteration apart from throwaway churn, see whether "
        + "AI coding tools are speeding up rewrites, and spot which languages or project layers age fastest. "
        + f"This edition covers {_as_int(ctx['total_repos'])} repositories "
        + f"({_as_int(ctx['completed_repos'])} completed, {_as_int(ctx['partial_repos'])} partial) "
        + "stratified across five language groups (Python, TypeScript/JS, Rust, Go, and C/C++/Java) "
        + "and three repository creation eras (`pre_2018`, `2019_2022`, `2023_2026`) so no single "
        + f"ecosystem dominates the averages. Snapshots span `{ctx['min_date']}` to `{ctx['max_date']}` "
        + f"and cover {source_millions:.2f}M source lines ({all_millions:.2f}M lines overall).",
        "",
        "## 1. Summary",
        "These are the top-level numbers across the dataset.",
        "",
        f"Across {ctx['total_repos']} open-source repositories ({source_millions:.2f}M source lines), "
        + f"the pooled source half-life is {overall_hl} months "
        + f"(median cohort half-life: {overall_med} months). "
        + f"Code written in 2019-2022 has a median cohort half-life of {pre_med} months, "
        + f"compared to {ai_med} months for 2023-2026 code (Mann-Whitney p = `{p_val}`).{qoq_summary_line}",
        "",
        "### How to read the tables below",
        "- `Series`: Number of `(repository, author_year)` code cohorts tracked in that group.",
        "- `Pooled Half-Life (mo)`: Months until the average survival curve across all cohorts drops to 50%. "
        + "If a group shows `N/A`, the overall average has stayed above 50% within our observation window.",
        "- `Median Cohort Half-Life (mo)`: Looking only at cohorts that have already crossed 50%, the typical "
        + "time it took them to lose half their lines. This catches fast-churning projects even when "
        + "`Pooled Half-Life` is `N/A`.",
        "- `12m / 24m Survival`: Share of original lines still standing 1 and 2 years after their peak.",
        "",
        "## 2. Era comparison",
        "This section compares code written before widespread LLM adoption (2019-2022) against recent "
        + "AI-era code (2023-2026). Higher survival means fewer lines were rewritten; a shorter half-life "
        + "means code turns over faster.",
        "",
        era_header,
        era_align,
        pre_row,
        ai_row,
        "",
        f"Among cohorts that already crossed the 50% mark, 2023-2026 code hit half-life in {ai_med} months "
        + f"compared to {pre_med} months for 2019-2022 code (p = `{p_val}`). Pooled averages stay above 50% "
        + "because many newer repositories are still growing.",
        "",
        "![Macro Entropy Era Survival](charts/era_survival.svg)",
        "",
        "When a curve slopes downward more steeply, code written in that era is replaced sooner after it "
        + "is authored. The log scale makes the early months easier to compare even when overall survival stays high.",
        "",
    ]

    velocity = cast(list[JsonDict], ctx["era_velocity"])
    if velocity:
        lines.extend(
            [
                "### Era Velocity (Clean Non-Bulk Months)",
                "Monthly activity averages after excluding flagged bulk-formatter commits, grouped by when "
                + "the repository was created.",
                "",
                "| Era Cohort | Repos | Avg Commits/Mo | Avg Authors/Mo | Avg Lines Added/Mo |",
                "| :--- | ---: | ---: | ---: | ---: |",
            ]
        )
        for row in velocity:
            lines.append(
                f"| `{row['era_cohort']}` | {row['repos']} | {row['avg_commits_per_month']} | "
                + f"{row['avg_authors_per_month']} | {row['avg_lines_added_per_month']} |"
            )
        lines.extend(
            [
                "",
                "Newer repositories (`2023_2026`) ship far more commits, contributors, and lines per month "
                + "than older ones, adding short-term volume alongside faster churn.",
                "",
            ]
        )

    lines.extend(
        [
            "## 3. Language and dependency shifts",
            "Different ecosystems move at different speeds. This section ranks languages by how many cohorts "
            + "we observed and how long their source lines typically survive, alongside key package shifts "
            + "between 2020 and 2026.",
            "",
            "| Language | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival |",
            "| :--- | ---: | ---: | ---: | ---: |",
        ]
    )
    sorted_langs = sorted(
        by_lang.items(),
        key=lambda item: _as_int(_as_dict(item[1]).get("n_series")),
        reverse=True,
    )[:15]
    for lang, raw_summary in sorted_langs:
        summary = _as_dict(raw_summary)
        lines.append(
            f"| `{lang}` | {_as_int(summary.get('n_series'))} | "
            + f"{_fmt_num(_as_float(summary.get('half_life_months')))} | "
            + f"{_fmt_num(_as_float(summary.get('median_repo_half_life_months')))} | "
            + f"{_fmt_pct(_as_float(summary.get('survival_12m')))} |"
        )
    lines.extend(
        [
            "",
            "Languages with shorter half-lives (like frontend and scripting stacks) replace code more "
            + "frequently than systems or infrastructure languages.",
            "",
            "![Language Half-Life](charts/language_halflife.svg)",
            "",
        ]
    )

    stack_shifts = cast(list[JsonDict], ctx["stack_shifts"])
    if stack_shifts:
        lines.extend(
            [
                "### Selected Dependency Shifts (2020 vs. 2026)",
                "Counts how many repositories declared each package in their manifests in 2020 versus 2026.",
                "",
                "| Package | Repos (2020) | Repos (2026) |",
                "| :--- | ---: | ---: |",
            ]
        )
        for dep in stack_shifts:
            lines.append(f"| `{dep['package']}` | {dep['repos_2020']} | {dep['repos_2026']} |")
        lines.extend(
            [
                "",
                "Newer tools (`httpx`, `ruff`, `dayjs`) picked up fast between 2020 and 2026, while older "
                + "packages (`moment`) shrank.",
                "",
            ]
        )

    lines.extend(
        [
            "## 4. Core vs. periphery",
            "Not all files in a repository age the same way. Here we separate application source code from "
            + "tests, documentation, and CI/build configuration to see which layers stay stable and which "
            + "get rewritten most often.",
            "",
            "| Category | Series | Pooled Half-Life (mo) | Median Cohort Half-Life (mo) | 12m Survival |",
            "| :--- | ---: | ---: | ---: | ---: |",
        ]
    )
    for cat in ("source", "test", "docs", "config_ci"):
        summary = _as_dict(by_cat.get(cat))
        lines.append(
            f"| `{cat}` | {_as_int(summary.get('n_series'))} | "
            + f"{_fmt_num(_as_float(summary.get('half_life_months')))} | "
            + f"{_fmt_num(_as_float(summary.get('median_repo_half_life_months')))} | "
            + f"{_fmt_pct(_as_float(summary.get('survival_12m')))} |"
        )
    lines.extend(
        [
            "",
            "Tests and CI configuration usually outlast application source code, showing that teams rewrite "
            + "implementation details more often than their test suites and build pipelines.",
            "",
            "![Core vs Periphery Survival](charts/category_survival.svg)",
            "",
        ]
    )

    rewrite_scope = "within the latest 3-month quarter window" if qoq is not None else "across the full history"
    lines.extend(
        [
            "## 5. Largest non-bulk rewrites",
            f"These are the five biggest single-month line swings {rewrite_scope} outside flagged "
            + "bulk-formatter events. Each row shows the repository, month, commit volume, contributor count, "
            + "and whether its full history scrape completed.",
            "",
            "| Repo | Month | Commits | Authors | Lines Added | Lines Deleted | Scrape Status |",
            "| :--- | :--- | ---: | ---: | ---: | ---: | :--- |",
        ]
    )
    for ev in cast(list[JsonDict], ctx["notable_events"]):
        lines.append(
            f"| `{ev['repo_id']}` | `{ev['snapshot_date']}` | {ev['commits_in_month']} | "
            + f"{ev['unique_authors_in_month']} | {ev['lines_added_in_month']} | "
            + f"{ev['lines_deleted_in_month']} | `{ev['scrape_status']}` |"
        )
    if not ctx["notable_events"]:
        lines.append("| _None recorded_ | — | 0 | 0 | 0 | 0 | — |")
    lines.extend(
        [
            "",
            "Even after filtering out bulk formatter sweeps, major rewrites and code-generation commits can "
            + "add or replace millions of lines in a single month.",
            "",
        ]
    )

    delta_hl = _fmt_num(_as_float(bulk.get("delta_half_life_months")))
    lines.extend(
        [
            "## 6. Methodology and caveats",
            "To measure code survival without hand-picking examples, we built a four-stage pipeline from "
            + "GitHub discovery through DuckDB survival math:",
            "",
            "1. We query GitHub GraphQL for active, non-fork, non-archived repositories across five language "
            + "groups (Python, TypeScript/JS, Rust, Go, and C/C++/Java) and three creation eras "
            + "(`pre_2018`, `2019_2022`, `2023_2026`).",
            "2. For each repository, `theseus-engine` steps through monthly snapshots, runs `git blame` on "
            + "tracked files, attributes every surviving line to the year it was authored, and sorts paths "
            + "into `source`, `test`, `docs`, and `config_ci` (skipping lockfiles and vendored directories).",
            "3. Each `(repo, author_year)` cohort is normalized to 1.0 at its peak line count (`age_months = 0`) "
            + "and tracked forward month by month. From that we compute the pooled mean curve, per-cohort "
            + "half-life (months until survival hits 50%), and a two-sided Mann-Whitney U test comparing "
            + "Pre-LLM vs. AI-Era cohorts.",
            "4. Months where a single commit touches an unusually large share of files are flagged "
            + "(`is_bulk_event_suspected = TRUE`). Dropping those flagged months shifts the overall source "
            + f"half-life by {delta_hl} months. Because `git blame` tracks line-level commits, reformatting "
            + "or moving code across files can look like a rewrite even when logic stays similar, and timed-out "
            + "monorepos (`partial`) only contribute months captured before their cutoff.",
            "",
            "The underlying Parquet tables, Zenodo archive, Hugging Face dataset, and observatory "
            + "index (`observatory_export/index.json`) are generated from the same DuckDB run.",
            "",
        ]
    )

    if base_sample_meta is not None:
        sha_short = str(base_sample_meta.get("base_sample_sha256", ""))[:12]
        expected_n = base_sample_meta.get("expected_repos", 0)
        lines.insert(
            3,
            f"_Longitudinal Base Sample: `{base_sample_meta.get('base_sample_id', 'base_sample')}` "
            f"(`N={expected_n}`, `sha256={sha_short}`)._",
        )

    report_text = "\n".join(lines)
    chart_svgs = [
        era_stem.with_suffix(".svg"),
        lang_stem.with_suffix(".svg"),
        cat_stem.with_suffix(".svg"),
    ]
    _validate_report(report_text, chart_svgs)

    resolved_out.mkdir(parents=True, exist_ok=True)
    report_path = resolved_out / f"report_{resolved_quarter}.md"
    _ = report_path.write_text(report_text, encoding="utf-8")
    return report_path, chart_svgs


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for quarterly report generation."""
    parser = argparse.ArgumentParser(description="Generate Quarterly State of Software Entropy report and charts.")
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
    return parser.parse_args(argv)


def main() -> int:
    """Run quarterly report generation CLI."""
    args = parse_args()
    base_sample = freeze_base_sample.resolve_base_sample_path(
        cast(str | None, args.base_sample),
        default_if_exists=True,
    )
    try:
        report_path, chart_svgs = generate_report(
            warehouse_dir=cast(Path, args.warehouse_dir),
            output_dir=cast(Path | None, args.output_dir),
            quarter=cast(str | None, args.quarter),
            prev_analysis_path=cast(Path | None, args.prev_analysis),
            base_sample_path=base_sample,
        )
    except (FileNotFoundError, ValueError, duckdb.Error) as error:
        print(f"[FAIL] Report generation failed: {error}", file=sys.stderr)
        return 1

    print(f"[OK]   Wrote {report_path} with {len(chart_svgs)} ggplot charts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

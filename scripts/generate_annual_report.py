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
from matplotlib.ticker import MaxNLocator

matplotlib.use("Agg")

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import (
    evaluate_hypotheses,
    freeze_base_sample,
    generate_quarterly_report,
    report_templates,
    warehouse_telemetry,
)

_ANNUAL_TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "templates" / "annual_report.md"

JsonDict = dict[str, object]

_PanelEntry = warehouse_telemetry.PanelEntry
_PanelSpec = warehouse_telemetry.PanelSpec

_ECOSYSTEM_MIGRATION_SPECS = warehouse_telemetry.ECOSYSTEM_MIGRATION_SPECS
_MIGRATION_PACKAGES = warehouse_telemetry.MIGRATION_PACKAGES
SIZE_TIER_ORDER = warehouse_telemetry.SIZE_TIER_ORDER
MONTH_NAMES = warehouse_telemetry.MONTH_NAMES
_AGENT_LABELS = warehouse_telemetry.AGENT_LABELS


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
    """Return equal 12-month ``(Sample A, Sample B)`` inclusive ``YYYY-MM`` ranges."""
    return warehouse_telemetry.compute_horizon_windows(year)


def _month_list(start_ym: str, end_ym: str) -> list[str]:
    return warehouse_telemetry.month_list(start_ym, end_ym)


def _fetch_wrapped_metrics(warehouse_dir: Path, year: int) -> JsonDict:
    return warehouse_telemetry.fetch_wrapped_metrics(warehouse_dir, year)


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


def _render_ecosystem_migrations_chart(
    stack_migrations: list[JsonDict],
    year: int,
    ecosystem_name: str,
    subtitle: str,
    nrows: int,
    ncols: int,
    panels: tuple[_PanelSpec, ...],
    out_stem: Path,
) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    role_styles = {
        "incumbent": ("#64748B", 2.0, 3.8, False),
        "incumbent2": ("#94A3B8", 1.8, 3.4, False),
        "challenger": ("#D94E34", 2.5, 4.4, True),
        "challenger2": ("#2563EB", 2.1, 3.8, False),
    }
    fig_h = 3.2 * nrows + 1.1
    fig, axes = plt.subplots(nrows, ncols, figsize=(10.2, fig_h), sharex=True)
    flat_axes = [ax for row in axes for ax in row]

    if stack_migrations:
        xs = [_as_int(r["snap_year"]) for r in stack_migrations]
        x_min = min(xs)
        x_max = max(xs)
        tick_years = [y for y in range(x_min, x_max + 1) if y % 4 == 0 or y == x_max]
        for ax, (panel_title, entries) in zip(flat_axes, panels, strict=False):
            _ = ax.grid(axis="x", visible=False)
            max_y = 1
            endpoints: list[tuple[float, float, str, str, bool]] = []
            for pkg, short_lbl, role in entries:
                color, lw, ms, bold = role_styles[role]
                ys = [_as_int(r.get(pkg)) for r in stack_migrations]
                _ = ax.plot(xs, ys, color=color, linewidth=lw, marker="o", markersize=ms)
                max_y = max(max_y, max(ys, default=0))
                endpoints.append((float(x_max), float(ys[-1]), f"{short_lbl} ({ys[-1]})", color, bold))
            y_top = max_y * 1.28
            _ = ax.set_xlim(x_min - 0.3, x_max + 1.0)
            _ = ax.set_ylim(0, y_top)
            _ = ax.set_xticks(tick_years)
            ax.tick_params(axis="x", labelsize=8.0)
            generate_quarterly_report.place_direct_labels(
                ax,
                endpoints,
                max_x=float(x_max),
                y_bounds=(0.0, y_top),
                x_pad=0.35,
                fontsize=7.8,
                min_gap_frac=0.14,
            )
            _ = ax.set_title(panel_title, loc="left", fontsize=9.8, fontweight="bold", color="#1F2937")
        for extra_ax in flat_axes[len(panels) :]:
            extra_ax.set_visible(False)
    else:
        for ax in flat_axes:
            _ = ax.text(0.5, 0.5, "No manifest migration data", ha="center", va="center")

    _ = fig.suptitle(
        f"{ecosystem_name} tooling migrations through {year}",
        x=0.05,
        y=0.98,
        ha="left",
        fontsize=13.0,
        fontweight="bold",
        color="#111827",
    )
    _ = fig.text(
        0.05,
        0.955 if nrows >= 4 else 0.935,
        f"{subtitle} (primary challenger in red, secondary in blue)",
        ha="left",
        fontsize=8.8,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(flat_axes[-1], f"{year} Wrapped", include_text=False)
    _ = fig.text(
        0.99,
        0.004,
        f"The Theseus Index ({year} Wrapped) · @Asifdotexe",
        ha="right",
        va="bottom",
        fontsize=8.0,
        color="#9CA3AF",
        alpha=0.85,
    )
    top_rect = 0.935 if nrows >= 4 else 0.905
    fig.tight_layout(rect=(0.0, 0.02, 0.94, top_rect), w_pad=3.2, h_pad=1.5)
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

    ax.xaxis.set_major_locator(MaxNLocator(nbins=6, integer=True))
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


def _fetch_ai_commit_metrics(warehouse_dir: Path, year: int) -> JsonDict | None:
    return warehouse_telemetry.fetch_ai_commit_metrics(warehouse_dir, year)


def _render_ai_adoption_chart(monthly: list[JsonDict], year: int, out_stem: Path) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    fig, ax = plt.subplots(figsize=(9.8, 5.2))
    xs = list(range(len(monthly)))
    co_vals = [_as_float(m["co_pct"]) for m in monthly]
    bot_vals = [_as_float(m["bot_pct"]) for m in monthly]
    labels = [_as_str(m["ym"]) for m in monthly]

    if xs:
        _ = ax.plot(xs, co_vals, color="#2563EB", linewidth=2.6, marker="o", markersize=3.8)
        _ = ax.plot(xs, bot_vals, color="#9CA3AF", linewidth=2.0, linestyle="--", marker="o", markersize=3.2)
        max_y = max([*co_vals, *bot_vals, 5.0])
        _ = ax.set_ylim(0.0, max_y * 1.2)
        _ = ax.set_xlim(-0.3, max(len(xs) - 1, 1) + 3.2)
        peak_idx = max(range(len(monthly)), key=lambda i: _as_float(monthly[i]["ai_pct"]))
        peak_m = monthly[peak_idx]
        _ = ax.annotate(
            f"Peak: {_as_float(peak_m['ai_pct']):.1f}% total\n({peak_m['ym']})",
            xy=(peak_idx, co_vals[peak_idx]),
            xytext=(max(peak_idx - 3.5, 0.2), min(max_y * 1.12, co_vals[peak_idx] + max_y * 0.14)),
            fontsize=8.3,
            color="#1E3A8A",
            arrowprops={"arrowstyle": "->", "color": "#2563EB", "lw": 1.0},
        )
        generate_quarterly_report.place_direct_labels(
            ax,
            [
                (float(xs[-1]), co_vals[-1], f"AI Co-authored ({co_vals[-1]:.1f}%)", "#2563EB", True),
                (float(xs[-1]), bot_vals[-1], f"AI Bots ({bot_vals[-1]:.1f}%)", "#6B7280", False),
            ],
            float(xs[-1]) + 0.3,
            (0.0, max_y * 1.2),
        )
        step = max(1, len(xs) // 8)
        tick_idx = xs[::step]
        _ = ax.set_xticks(tick_idx)
        _ = ax.set_xticklabels([labels[i] for i in tick_idx], fontsize=8.2)
    else:
        _ = ax.text(0.5, 0.5, "Insufficient monthly AI commit data", ha="center", va="center", transform=ax.transAxes)

    ax.xaxis.grid(False)
    _ = ax.set_ylabel("Share of Monthly Commits (%)")
    _ = ax.set_title(
        f"AI-attributed commits surged in {year}, led by human+AI co-authoring",
        loc="left",
        fontsize=12.5,
        fontweight="bold",
        pad=22,
        color="#111827",
    )
    _ = ax.text(
        0.0,
        1.02,
        "Monthly share of commits with AI co-author trailers vs. autonomous AI bot authors",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.8,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(ax, f"{year} Wrapped", include_text=False)
    _ = fig.text(
        0.99,
        0.005,
        f"The Theseus Index ({year} Wrapped) · @Asifdotexe",
        ha="right",
        va="bottom",
        fontsize=8.0,
        color="#9CA3AF",
        alpha=0.85,
    )
    fig.tight_layout(rect=(0.0, 0.03, 1.0, 1.0))
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def _render_ai_agents_chart(agents: list[JsonDict], year: int, out_stem: Path) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    fig, ax = plt.subplots(figsize=(9.5, 5.2))
    top_agents = list(reversed(agents[:9]))
    if top_agents:
        names = [_as_str(a["family"]) for a in top_agents]
        counts = [_as_int(a["commits"]) for a in top_agents]
        shares = [_as_float(a["share_pct"]) for a in top_agents]
        colors = ["#2563EB" if i == len(top_agents) - 1 else "#CBD5E1" for i in range(len(top_agents))]
        bars = ax.barh(names, counts, color=colors, height=0.62)
        max_c = max(counts) or 1
        _ = ax.set_xlim(0.0, max_c * 1.28)
        for bar, cnt, pct in zip(bars, counts, shares, strict=True):
            _ = ax.text(
                bar.get_width() + max_c * 0.015,
                bar.get_y() + bar.get_height() / 2.0,
                f"{cnt:,} ({pct:.1f}%)",
                va="center",
                ha="left",
                fontsize=8.6,
                color="#111827",
                fontweight="bold" if cnt == max_c else "normal",
            )
        top_name = names[-1]
        top_pct = shares[-1]
        title = f"{top_name} accounts for {top_pct:.1f}% of observable AI-attributed commits"
    else:
        title = "Observable AI coding agent share"
        _ = ax.text(0.5, 0.5, "No AI agent commits observed", ha="center", va="center", transform=ax.transAxes)

    ax.grid(False)
    ax.spines["bottom"].set_visible(False)
    _ = ax.set_xticks([])
    _ = ax.set_title(title, loc="left", fontsize=12.5, fontweight="bold", pad=22, color="#111827")
    _ = ax.text(
        0.0,
        1.02,
        "Explicit author handles and Co-authored-by trailers across all snapshots (silent IDE completions excluded)",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.4,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(ax, f"{year} Wrapped")
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def _render_ai_hygiene_chart(hygiene: dict[str, dict[str, float]], year: int, out_stem: Path) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    fig, ax = plt.subplots(figsize=(9.8, 4.9))
    tiers = [
        ("Zero-AI (0%)", "#9CA3AF"),
        ("Low-AI (<10%)", "#60A5FA"),
        ("High-AI (>=10%)", "#2563EB"),
    ]
    metrics_spec = [
        ("rev_pct", "Explicit Reverts (%)"),
        ("wknd_pct", "Weekend Commits (%)"),
        ("burst_pct", "<5m Burst Commits (%)"),
        ("conv_pct", "Conventional Commits (%)"),
    ]
    ys = list(range(len(metrics_spec)))
    all_vals: list[float] = []
    for y_idx, (key, _label) in enumerate(metrics_spec):
        row_vals = [hygiene.get(t_name, {}).get(key, 0.0) for t_name, _ in tiers]
        all_vals.extend(row_vals)
        _ = ax.plot([min(row_vals), max(row_vals)], [y_idx, y_idx], color="#E5E7EB", linewidth=3.0, zorder=1)
        tight_cluster = (max(row_vals) - min(row_vals)) < 2.0
        for idx, (t_name, color) in enumerate(tiers):
            val = hygiene.get(t_name, {}).get(key, 0.0)
            _ = ax.scatter(val, y_idx, color=color, s=75, zorder=3)
            va = "bottom" if idx != 1 else "top"
            dy = 0.14 if idx != 1 else -0.18
            dx = 0.0
            ha = "center"
            if tight_cluster:
                if idx == 0:
                    dx, ha = -0.8, "right"
                elif idx == 2:
                    dx, ha = 0.8, "left"
            _ = ax.text(val + dx, y_idx + dy, f"{val:.1f}%", ha=ha, va=va, fontsize=8.0, color=color, fontweight="bold")

    max_x = max([*all_vals, 10.0])
    _ = ax.set_xlim(-2.0, max_x * 1.15)
    _ = ax.set_ylim(-0.6, len(metrics_spec) - 0.3)
    _ = ax.set_yticks(ys)
    _ = ax.set_yticklabels([lbl for _, lbl in metrics_spec], fontsize=9.2)
    ax.yaxis.grid(False)
    for idx, (t_name, color) in enumerate(tiers):
        _ = ax.text(
            0.02 + idx * 0.24,
            0.94,
            f"● {t_name}",
            transform=ax.transAxes,
            fontsize=8.6,
            fontweight="bold",
            color=color,
        )

    z_msg = hygiene.get("Zero-AI (0%)", {}).get("msg_chars", 0.0)
    h_msg = hygiene.get("High-AI (>=10%)", {}).get("msg_chars", 0.0)
    _ = ax.set_title(
        "High-AI months burst nearly 2x as often and use 2x more conventional commits",
        loc="left",
        fontsize=12.2,
        fontweight="bold",
        pad=22,
        color="#111827",
    )
    _ = ax.text(
        0.0,
        1.02,
        f"2023-{year} repo-months by AI share (weighted msg length: {z_msg:.0f} vs. {h_msg:.0f} chars)",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.6,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(ax, f"{year} Wrapped")
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def _render_ai_language_era_chart(lang_era: list[JsonDict], year: int, out_stem: Path) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    fig, ax = plt.subplots(figsize=(9.5, 4.8))
    if lang_era:
        ys = list(range(len(lang_era)))
        pre_vals = [_as_float(r["pre_2018"]) for r in lang_era]
        new_vals = [_as_float(r["era_2023"]) for r in lang_era]
        names = [
            {"Typescript_Js": "TypeScript / JS"}.get(_as_str(r["language"]), _as_str(r["language"])) for r in lang_era
        ]
        for y_idx, (pv, nv) in enumerate(zip(pre_vals, new_vals, strict=True)):
            _ = ax.plot([pv, nv], [y_idx, y_idx], color="#CBD5E1", linewidth=2.8, zorder=1)
            _ = ax.scatter(pv, y_idx, color="#9CA3AF", s=70, zorder=3)
            _ = ax.scatter(nv, y_idx, color="#2563EB", s=80, zorder=4)
            _ = ax.text(pv - 0.25, y_idx, f"{pv:.1f}%", va="center", ha="right", fontsize=8.3, color="#6B7280")
            _ = ax.text(
                nv + 0.25,
                y_idx,
                f"{nv:.1f}%",
                va="center",
                ha="left",
                fontsize=8.5,
                color="#2563EB",
                fontweight="bold",
            )
        max_v = max([*pre_vals, *new_vals, 5.0])
        _ = ax.set_xlim(-1.8, max_v * 1.22)
        _ = ax.set_ylim(-0.6, len(lang_era) + 0.35)
        _ = ax.set_yticks(ys)
        _ = ax.set_yticklabels(names, fontsize=9.2)
        _ = ax.text(
            0.02,
            0.96,
            "● Pre-2018 Repos",
            transform=ax.transAxes,
            va="top",
            fontsize=8.6,
            color="#6B7280",
            fontweight="bold",
        )
        _ = ax.text(
            0.24,
            0.96,
            "● 2023-2026 Repos",
            transform=ax.transAxes,
            va="top",
            fontsize=8.6,
            color="#2563EB",
            fontweight="bold",
        )
    else:
        _ = ax.text(0.5, 0.5, "No metadata strata available", ha="center", va="center", transform=ax.transAxes)

    ax.yaxis.grid(False)
    _ = ax.set_xlabel("AI-Attributed Commit Share (%)")
    _ = ax.set_title(
        "Newer repositories adopt AI coding workflows far faster than legacy codebases",
        loc="left",
        fontsize=12.2,
        fontweight="bold",
        pad=22,
        color="#111827",
    )
    _ = ax.text(
        0.0,
        1.02,
        f"2023-{year} AI commit share (%) by language stratum: Pre-2018 vs. 2023-2026 repos",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.6,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(ax, f"{year} Wrapped", include_text=False)
    _ = fig.text(
        0.99,
        0.005,
        f"The Theseus Index ({year} Wrapped) · @Asifdotexe",
        ha="right",
        va="bottom",
        fontsize=8.0,
        color="#9CA3AF",
        alpha=0.85,
    )
    fig.tight_layout(rect=(0.0, 0.03, 1.0, 1.0))
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


def _render_ai_language_year_chart(lang_year: list[JsonDict], year: int, out_stem: Path) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    fig, ax = plt.subplots(figsize=(9.5, 4.6))
    ordered = list(reversed(lang_year))
    if ordered:
        names = [
            {"Typescript_Js": "TypeScript / JS"}.get(_as_str(r["language"]), _as_str(r["language"])) for r in ordered
        ]
        counts = [_as_int(r["ai_commits"]) for r in ordered]
        pcts = [_as_float(r["ai_pct"]) for r in ordered]
        colors = ["#2563EB" if i == len(ordered) - 1 else "#CBD5E1" for i in range(len(ordered))]
        bars = ax.barh(names, counts, color=colors, height=0.58)
        max_c = max(counts) or 1
        _ = ax.set_xlim(0.0, max_c * 1.32)
        for bar, cnt, pct in zip(bars, counts, pcts, strict=True):
            _ = ax.text(
                bar.get_width() + max_c * 0.015,
                bar.get_y() + bar.get_height() / 2.0,
                f"{cnt:,} ({pct:.1f}%)",
                va="center",
                ha="left",
                fontsize=8.6,
                color="#111827",
                fontweight="bold" if cnt == max_c else "normal",
            )
        title = f"{names[-1]} led in total AI-written commits in {year} ({counts[-1]:,})"
    else:
        title = f"AI-written commits by language in {year}"
        _ = ax.text(0.5, 0.5, "No language data available", ha="center", va="center", transform=ax.transAxes)

    ax.grid(False)
    ax.spines["bottom"].set_visible(False)
    _ = ax.set_xticks([])
    _ = ax.set_title(title, loc="left", fontsize=12.5, fontweight="bold", pad=22, color="#111827")
    _ = ax.text(
        0.0,
        1.02,
        f"Total AI-attributed commits and share of ecosystem commits (Dec {year - 1}-Nov {year})",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.6,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(ax, f"{year} Wrapped")
    fig.tight_layout()
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


_HYP_SHORT_LABELS: dict[str, str] = {
    "H1": "H1: AI-era faster turnover [δ]",
    "H2": "H2: Tests/CI outlast source [r]",
    "H3": "H3: Larger teams churn faster [ρ]",
    "H4": "H4: Large repos hold code longer [δ]",
    "H5": "H5: Static typing outlasts dynamic [δ]",
    "H6": "H6: Bot share lowers survival [ρ]",
}


def _format_p_value(p_val: object, *, compact: bool = True) -> str:
    if not isinstance(p_val, (int, float)):
        return "insufficient n" if compact else "N/A"
    if p_val < 0.0001:
        return "p < 0.0001" if compact else "< 0.0001"
    return f"p={p_val:.4f}" if compact else f"= {p_val:.4f}"


def _render_hypotheses_chart(hypotheses: list[JsonDict], year: int, out_stem: Path) -> None:
    generate_quarterly_report.apply_swd_rcparams()
    fig, ax = plt.subplots(figsize=(10.2, 5.4))
    ordered = list(reversed(hypotheses))
    if ordered:
        labels = [_HYP_SHORT_LABELS.get(_as_str(h["id"]), _as_str(h["id"])) for h in ordered]
        effects: list[float] = []
        colors: list[str] = []
        annots: list[str] = []
        for h in ordered:
            eff = h.get("effect_size")
            val = float(eff) if isinstance(eff, (int, float)) else 0.0
            effects.append(val)
            verdict = _as_str(h.get("verdict"))
            colors.append("#2563EB" if verdict == "Supported" else "#9CA3AF")
            p_str = _format_p_value(h.get("p_adj"), compact=True)
            if verdict == "Supported":
                annots.append(f"{val:+.3f} | Supported ({p_str})")
            elif verdict == "Null Retained":
                annots.append(f"{val:+.3f} | Null Retained ({p_str})")
            else:
                annots.append(f"N/A ({p_str})")

        _ = ax.axvline(0.0, color="#6B7280", linewidth=1.2, linestyle="--", zorder=1)
        _ = ax.barh(labels, effects, color=colors, height=0.55, zorder=2)
        min_e = min([*effects, -0.05])
        max_e = max([*effects, 0.05])
        span = max(max_e - min_e, 0.2)
        _ = ax.set_xlim(min_e - span * 0.95, max_e + span * 0.85)
        _ = ax.set_ylim(-0.6, len(ordered) + 0.15)
        for y_idx, (val, note, color) in enumerate(zip(effects, annots, colors, strict=True)):
            ha = "left" if val >= 0 else "right"
            pad = span * 0.025 if val >= 0 else -span * 0.025
            _ = ax.text(
                val + pad,
                y_idx,
                note,
                va="center",
                ha=ha,
                fontsize=8.3,
                color="#1E3A8A" if color == "#2563EB" else "#4B5563",
                fontweight="bold" if color == "#2563EB" else "normal",
            )
        _ = ax.text(
            0.02,
            0.95,
            "● Supported (Real Difference, p_adj < 0.05)",
            transform=ax.transAxes,
            va="top",
            fontsize=8.4,
            color="#2563EB",
            fontweight="bold",
        )
        _ = ax.text(
            0.52,
            0.95,
            "● Null Retained (No Proven Difference)",
            transform=ax.transAxes,
            va="top",
            fontsize=8.4,
            color="#6B7280",
            fontweight="bold",
        )
    else:
        _ = ax.text(0.5, 0.5, "No hypothesis results available", ha="center", va="center", transform=ax.transAxes)

    ax.yaxis.grid(False)
    _ = ax.set_xlabel("Signed Effect Size (0.00 = No Difference)", labelpad=6)
    _ = ax.text(
        0.0,
        -0.21,
        "← Lower survival / Faster churn",
        transform=ax.transAxes,
        ha="left",
        va="top",
        fontsize=8.2,
        color="#4B5563",
    )
    _ = ax.text(
        1.0,
        -0.21,
        "Higher survival / Longer-lived →",
        transform=ax.transAxes,
        ha="right",
        va="top",
        fontsize=8.2,
        color="#4B5563",
    )
    supported_n = sum(1 for h in hypotheses if _as_str(h.get("verdict")) == "Supported")
    _ = ax.set_title(
        f"{supported_n} of {len(hypotheses)} codebase hypotheses are supported by the data",
        loc="left",
        fontsize=12.5,
        fontweight="bold",
        pad=22,
        color="#111827",
    )
    _ = ax.text(
        0.0,
        1.02,
        "Standardized effect sizes (δ, r, ρ on [-1, +1]; Holm-Bonferroni adjusted; 0.00 = no difference)",
        transform=ax.transAxes,
        ha="left",
        va="bottom",
        fontsize=8.5,
        color="#6B7280",
    )
    generate_quarterly_report.add_watermark(ax, f"{year} Wrapped", include_text=False)
    _ = fig.text(
        0.99,
        0.01,
        f"The Theseus Index ({year} Wrapped) · @Asifdotexe",
        ha="right",
        va="bottom",
        fontsize=8.0,
        color="#9CA3AF",
        alpha=0.85,
    )
    fig.tight_layout(rect=(0.0, 0.05, 1.0, 1.0))
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_stem.with_suffix(".png"), format="png", dpi=160, bbox_inches="tight")
    plt.close(fig)


_SIDENOTE_OPEN_RE = re.compile(r'\{%\s*sidenote\s+"([a-z0-9-]+)"\s*%\}')
_SIDENOTE_CLOSE_RE = re.compile(r"\{%\s*endsidenote\s*%\}")


def _validate_wrapped_report(
    markdown_text: str,
    png_paths: list[Path],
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
        "## 2. Methodology: Fair Year-over-Year Comparison",
        "## 3. Empirical Findings",
        "## 4. Discussion and Threats to Validity",
        "## 5. Conclusion and Open Data",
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
        ai_metrics = _fetch_ai_commit_metrics(active_warehouse, year)
    a_start, a_end = cast(tuple[str, str], metrics["a_range"])
    b_start, b_end = cast(tuple[str, str], metrics["b_range"])
    languages_yoy = cast(list[JsonDict], metrics["languages_yoy"])
    top_packages = cast(list[JsonDict], metrics["top_packages"])
    package_movers = cast(list[JsonDict], metrics["package_movers"])
    bot_a = cast(list[float], metrics["bot_a"])
    bot_b = cast(list[float], metrics["bot_b"])
    ret_a = cast(dict[str, float], metrics["ret_a"])
    ret_b = cast(dict[str, float], metrics["ret_b"])
    ret_counts_a = cast(dict[str, int], metrics["ret_counts_a"])
    ret_counts_b = cast(dict[str, int], metrics["ret_counts_b"])
    stack_migrations = cast(list[JsonDict], metrics["stack_migrations"])
    dependency_bloat = cast(list[JsonDict], metrics["dependency_bloat"])

    lang_stem = charts_dir / "wrapped_languages_yoy"
    pkg_stem = charts_dir / "wrapped_packages"
    bot_stem = charts_dir / "wrapped_bot_ratio"
    ret_stem = charts_dir / "wrapped_retention_by_size"
    bloat_stem = charts_dir / "wrapped_dependency_bloat"

    _render_languages_chart(languages_yoy, year, lang_stem)
    _render_packages_chart(top_packages, year, pkg_stem)
    _render_bot_ratio_chart(bot_a, bot_b, year, bot_stem)
    _render_retention_slopegraph(ret_a, ret_b, year, ret_stem)
    mig_pngs: list[Path] = []
    for stem_name, eco_name, eco_sub, nrows, ncols, panels in _ECOSYSTEM_MIGRATION_SPECS:
        eco_stem = charts_dir / stem_name
        _render_ecosystem_migrations_chart(
            stack_migrations,
            year,
            eco_name,
            eco_sub,
            nrows,
            ncols,
            panels,
            eco_stem,
        )
        mig_pngs.append(eco_stem.with_suffix(".png"))
    _render_dependency_bloat_chart(dependency_bloat, year, bloat_stem)
    hyp_stem = charts_dir / "wrapped_hypotheses_summary"
    _render_hypotheses_chart(cast(list[JsonDict], hyp_res.get("hypotheses") or []), year, hyp_stem)

    ai_pngs: list[Path] = []
    if ai_metrics is not None:
        ai_adopt_stem = charts_dir / "wrapped_ai_adoption_surge"
        ai_agents_stem = charts_dir / "wrapped_ai_agents_share"
        ai_hygiene_stem = charts_dir / "wrapped_ai_hygiene_comparison"
        ai_lang_era_stem = charts_dir / "wrapped_ai_by_language_era"
        ai_lang_yr_stem = charts_dir / "wrapped_ai_by_language_year"
        _render_ai_adoption_chart(cast(list[JsonDict], ai_metrics["monthly"]), year, ai_adopt_stem)
        _render_ai_agents_chart(cast(list[JsonDict], ai_metrics["agents"]), year, ai_agents_stem)
        _render_ai_hygiene_chart(
            cast(dict[str, dict[str, float]], ai_metrics["hygiene"]),
            year,
            ai_hygiene_stem,
        )
        _render_ai_language_era_chart(cast(list[JsonDict], ai_metrics["lang_era"]), year, ai_lang_era_stem)
        _render_ai_language_year_chart(cast(list[JsonDict], ai_metrics["lang_year"]), year, ai_lang_yr_stem)
        ai_pngs = [
            ai_adopt_stem.with_suffix(".png"),
            ai_agents_stem.with_suffix(".png"),
            ai_hygiene_stem.with_suffix(".png"),
            ai_lang_era_stem.with_suffix(".png"),
            ai_lang_yr_stem.with_suffix(".png"),
        ]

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

    excerpt_text = (
        f"Year-end comparative survival, dependency, and automation analysis across {matched_n} "
        + f"matched open-source repositories over equal 12-month windows ({year - 1} vs. {year})."
    )
    lang_rows = [
        f"| `{item['language']}` | {item['share_a_pct']}% | {item['share_b_pct']}% | "
        + f"{_as_float(item['share_delta_pp']):+.2f} pp |"
        for item in [*gainers, *losers]
    ]
    if not lang_rows:
        lang_rows = ["| _None_ | 0% | 0% | 0.00 pp |"]

    pkg_rows = [f"| `{pkg['ecosystem']}` | `{pkg['package']}` | {pkg['repos_b']} |" for pkg in top_packages]
    if not pkg_rows:
        pkg_rows = ["| _None_ | _None_ | 0 |"]

    package_movers_section = ""
    if package_movers:
        mv_lines = [
            f"Table 3 lists the fastest-rising dependencies between {year - 1} and {year}.",
            "",
            f"| Ecosystem | Package | {year - 1} Repos | {year} Repos | Delta |",
            "| :--- | :--- | ---: | ---: | ---: |",
        ]
        for mv in package_movers:
            mv_lines.append(
                f"| `{mv['ecosystem']}` | `{mv['package']}` | {mv['repos_a']} | {mv['repos_b']} | "
                + f"{_as_int(mv['delta']):+} |"
            )
        mv_lines.extend(
            [
                "",
                "Rising manifest counts show which libraries gained adoption across active repositories "
                + "over the past twelve months.",
            ]
        )
        package_movers_section = "\n".join(mv_lines)

    bot_delta = bot_avg_b - bot_avg_a
    bot_dir = "increased" if bot_delta >= 0 else "decreased"

    ret_rows = []
    for tier in SIZE_TIER_ORDER:
        na = ret_counts_a.get(tier, 0)
        nb = ret_counts_b.get(tier, 0)
        va = f"{ret_a[tier]:.1f}%" if tier in ret_a else "N/A"
        vb = f"{ret_b[tier]:.1f}%" if tier in ret_b else "N/A"
        ret_rows.append(f"| {tier} | {na} | {va} | {nb} | {vb} |")

    def _effect_magnitude_label(effect_label: object, val: float) -> str:
        abs_v = abs(val)
        label_s = _as_str(effect_label)
        if "Cliff" in label_s:
            if abs_v < 0.147:
                return "negligible"
            if abs_v < 0.33:
                return "small"
            if abs_v < 0.474:
                return "medium"
            return "large"
        if abs_v < 0.10:
            return "negligible"
        if abs_v < 0.30:
            return "small"
        if abs_v < 0.50:
            return "medium"
        return "large"

    hyp_qa_lines: list[str] = []
    for h in cast(list[JsonDict], hyp_res.get("hypotheses") or []):
        hid = _as_str(h.get("id")).lower()
        verdict = _as_str(h.get("verdict"))
        eff = h.get("effect_size")
        eff_val = float(eff) if isinstance(eff, (int, float)) else None
        padj_expr = _format_p_value(h.get("p_adj"), compact=False)
        eff_str = f"{h['effect_label']} = {eff_val:+.4f}" if eff_val is not None else "N/A"
        med_delta = h.get("median_delta")
        extra_note = ""
        if hid == "h2" and isinstance(med_delta, (int, float)):
            extra_note = (
                f"; median delta = {med_delta:+.4f} "
                + "(Wilcoxon tests signed rank sums of non-zero pairs, so a directional shift "
                + "can be statistically significant even when tied zeros leave the median delta at 0.0000)"
            )
        if verdict == "Supported":
            mag = _effect_magnitude_label(h.get("effect_label"), eff_val) if eff_val is not None else "unknown"
            if eff_val is None:
                capsule = "Yes, the data shows a statistically real difference beyond random chance."
            elif mag == "negligible":
                capsule = (
                    f"Yes, statistically detectable across {h['n_a']:,} vs. {h['n_b']:,} samples "
                    + f"(adjusted p {padj_expr}), though the practical effect size is negligible ({eff_val:+.3f})."
                )
            else:
                capsule = (
                    f"Yes, the {h['n_a']:,} vs. {h['n_b']:,} cohort comparison shows a {mag} difference "
                    + f"(effect {eff_val:+.3f}, adjusted p {padj_expr}) that is unlikely to be random chance."
                )
            check_label = f"Supported ({mag} effect)" if eff_val is not None else "Supported"
        elif verdict == "Null Retained":
            capsule = (
                f"No, across {h['n_a']:,} vs. {h['n_b']:,} samples (effect {eff_val:+.3f}, adjusted p {padj_expr}), "
                + "we didn't find strong enough proof to rule out random chance."
                if eff_val is not None
                else "No, we didn't find strong enough proof to rule out random chance."
            )
            check_label = "Null Retained"
        else:
            capsule = "Inconclusive, fewer than 5 matched cohorts or repositories were available to test this."
            check_label = "Insufficient Data"
        sidenote = (
            f'{{% sidenote "{hid}-method" %}}'
            + f"Null hypothesis ($H_0$): {h['null_hypothesis']} "
            + "Alternative hypothesis ($H_1$): A statistically significant difference exists. "
            + f"Method: {h['test']} at matched cohort age $t = 12$ months "
            + f"(n = {h['n_a']} vs. {h['n_b']}), {eff_str}, Holm-Bonferroni adjusted "
            + f"$p_{{\\text{{adj}}}} {padj_expr}${extra_note}.{{% endsidenote %}}"
        )
        hyp_qa_lines.extend(
            [
                f"#### {h['id']}. {h['question']}",
                capsule,
                "",
                f"- **Check details:** {check_label} {sidenote}",
                "",
            ]
        )

    ai_commits_section = ""
    if ai_metrics is not None:
        ai_commits_section = "\n".join(
            [
                "### 3.7 AI-Attributed Commit Telemetry & Workflow Shifts",
                "Using zero-blame commit-header telemetry (`ai_commits.parquet`), Figures 11 through 15 "
                + "break down how AI-attributed commits grew, which agent families appear in public Git "
                + "trailers, how commit hygiene shifts across Zero-AI, Low-AI, and High-AI repo-months, "
                + f"and which language ecosystems absorbed the most AI-written commits in {year}.",
                "",
                "![Monthly line chart showing share of commits with AI co-author trailers versus autonomous AI bot "
                + f"authors]({img_prefix}/wrapped_ai_adoption_surge.png)",
                "",
                "*Figure 11: Monthly share of commits with AI co-author trailers versus autonomous AI bot authors.*",
                "",
                "- **How to read this chart:** The X-axis tracks months chronologically, and the Y-axis shows the "
                + "percentage of commits carrying AI co-author trailers or autonomous AI-agent author metadata.",
                "",
                "**Interpretation:**",
                "<!-- TODO: Add author interpretation / developer takeaway for Figure 11. -->",
                "",
                "![Horizontal bar chart showing observable share of AI coding agents across commit authors and "
                + f"trailers]({img_prefix}/wrapped_ai_agents_share.png)",
                "",
                "*Figure 12: Distribution of observable AI coding agents across commit authors and trailers.*",
                "",
                "- **How to read this chart:** The Y-axis lists observable AI agent families, and the X-axis / "
                + "bar labels show their share of all AI-attributed commits.",
                "",
                "**Interpretation:**",
                "<!-- TODO: Add author interpretation / developer takeaway for Figure 12. -->",
                "",
                "![Multi-panel bar chart comparing commit burstiness, conventional commits, weekend commits, and "
                + "revert rates across Zero-AI, Low-AI, and High-AI tiers]"
                + f"({img_prefix}/wrapped_ai_hygiene_comparison.png)",
                "",
                "*Figure 13: Burstiness, conventional commits, weekend commits, and explicit reverts by AI tier.*",
                "",
                "- **How to read this chart:** Each panel compares Zero-AI, Low-AI, and High-AI repo-months "
                + "across four workflow metrics (X-axis = AI tier, Y-axis = metric rate/score).",
                "",
                "**Interpretation:**",
                "<!-- TODO: Add author interpretation / developer takeaway for Figure 13. -->",
                "",
                "![Dumbbell chart comparing AI-attributed commit share in Pre-2018 versus 2023-2026 repositories "
                + f"across programming languages]({img_prefix}/wrapped_ai_by_language_era.png)",
                "",
                "*Figure 14: AI-attributed commit share in Pre-2018 versus 2023-2026 repositories by language.*",
                "",
                "- **How to read this chart:** The Y-axis lists programming languages and the X-axis compares "
                + "AI-attributed commit share (%) between mature Pre-2018 repos and newer 2023-2026 repos.",
                "",
                "**Interpretation:**",
                "<!-- TODO: Add author interpretation / developer takeaway for Figure 14. -->",
                "",
                "![Horizontal bar chart ranking programming languages by total AI-attributed commits and ecosystem "
                + f"share in {year}]({img_prefix}/wrapped_ai_by_language_year.png)",
                "",
                f"*Figure 15: Total AI-attributed commits and share by language ecosystem in {year} (Dec-Nov).*",
                "",
                "- **How to read this chart:** The Y-axis ranks languages by AI-attributed commits in "
                + f"{year}, while the X-axis and labels show commit counts and ecosystem share.",
                "",
                "**Interpretation:**",
                "<!-- TODO: Add author interpretation / developer takeaway for Figure 15. -->",
            ]
        )

    report_text = report_templates.render_markdown_template(
        _ANNUAL_TEMPLATE_PATH,
        {
            "year": year,
            "prev_year": year - 1,
            "next_year": year + 1,
            "today_iso": today_iso,
            "excerpt_text": excerpt_text,
            "matched_n": matched_n,
            "a_start": a_start,
            "a_end": a_end,
            "b_start": b_start,
            "b_end": b_end,
            "bot_avg_a": f"{bot_avg_a:.2f}",
            "bot_avg_b": f"{bot_avg_b:.2f}",
            "bot_dir": bot_dir,
            "base_sample_note": base_sample_note,
            "img_prefix": img_prefix,
            "language_share_rows": "\n".join(lang_rows),
            "top_packages_rows": "\n".join(pkg_rows),
            "package_movers_section": package_movers_section,
            "retention_rows": "\n".join(ret_rows),
            "hypotheses_qa": "\n".join(hyp_qa_lines).rstrip(),
            "ai_commits_section": ai_commits_section,
        },
    )
    png_paths = [
        lang_stem.with_suffix(".png"),
        pkg_stem.with_suffix(".png"),
        bot_stem.with_suffix(".png"),
        ret_stem.with_suffix(".png"),
        *mig_pngs,
        bloat_stem.with_suffix(".png"),
        hyp_stem.with_suffix(".png"),
        *ai_pngs,
    ]
    _validate_wrapped_report(report_text, png_paths)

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

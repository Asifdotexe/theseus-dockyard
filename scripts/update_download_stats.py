"""Fetch Hugging Face and Zenodo download stats, persist weekly history, and render dual-theme README SVGs."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, cast

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

HF_DATASET_ID = "AsifSayyed/theseus-warehouse"
ZENODO_RECORD_ID = "25393776"
STATS_START_MARKER = "<!-- DOWNLOAD_STATS_START -->"
STATS_END_MARKER = "<!-- DOWNLOAD_STATS_END -->"

JsonDict = dict[str, object]
FetchJsonFn = Callable[[str], JsonDict]


def _default_fetch_json(url: str) -> JsonDict:
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "theseus-dockyard-stats"},
        method="GET",
    )
    with cast(BinaryIO, urllib.request.urlopen(req, timeout=30)) as resp:
        return cast(JsonDict, json.loads(resp.read().decode("utf-8")))


def _as_int(value: object, default: int = 0) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def fetch_hf_stats(
    dataset_id: str = HF_DATASET_ID,
    fetch_fn: FetchJsonFn = _default_fetch_json,
) -> tuple[int, int]:
    """Fetch 30-day and all-time download counts from Hugging Face Hub API.

    :param dataset_id: Hugging Face dataset repository ID.
    :param fetch_fn: HTTP JSON fetcher (injectable for testing).
    """
    url = f"https://huggingface.co/api/datasets/{dataset_id}?expand[]=downloads&expand[]=downloadsAllTime"
    payload = fetch_fn(url)
    return _as_int(payload.get("downloads")), _as_int(payload.get("downloadsAllTime"))


def fetch_zenodo_stats(
    record_id: str = ZENODO_RECORD_ID,
    fetch_fn: FetchJsonFn = _default_fetch_json,
) -> tuple[int, int]:
    """Fetch cumulative and unique download counts from Zenodo REST API.

    :param record_id: Zenodo record ID.
    :param fetch_fn: HTTP JSON fetcher (injectable for testing).
    """
    url = f"https://zenodo.org/api/records/{record_id}"
    payload = fetch_fn(url)
    raw_stats = payload.get("stats")
    stats = cast(JsonDict, raw_stats) if isinstance(raw_stats, dict) else {}
    return _as_int(stats.get("downloads")), _as_int(stats.get("unique_downloads"))


def update_stats_history(
    stats_path: Path,
    *,
    date_str: str,
    hf_30d: int,
    hf_all_time: int,
    zenodo_total: int,
    zenodo_unique: int,
) -> list[JsonDict]:
    """Idempotently append or update a snapshot entry in ``data/download_stats.json``.

    :param stats_path: Path to ``data/download_stats.json``.
    :param date_str: UTC date key in ``YYYY-MM-DD`` format.
    :param hf_30d: Hugging Face trailing 30-day downloads.
    :param hf_all_time: Hugging Face cumulative all-time downloads.
    :param zenodo_total: Zenodo cumulative downloads.
    :param zenodo_unique: Zenodo cumulative unique downloads.
    """
    entries: list[JsonDict] = []
    if stats_path.exists():
        raw = cast(object, json.loads(stats_path.read_text(encoding="utf-8")))
        if isinstance(raw, dict):
            raw_entries = raw.get("snapshots")
            if isinstance(raw_entries, list):
                entries = [cast(JsonDict, e) for e in raw_entries if isinstance(e, dict)]

    prev_zenodo = 0
    for e in entries:
        if e.get("date") != date_str:
            prev_zenodo = max(prev_zenodo, _as_int(e.get("zenodo_total")))
            hf_all_time = max(hf_all_time, _as_int(e.get("hf_all_time")))

    zenodo_total = max(zenodo_total, prev_zenodo)
    zenodo_weekly_delta = max(0, zenodo_total - prev_zenodo) if entries else zenodo_total

    new_entry: JsonDict = {
        "date": date_str,
        "hf_30d": hf_30d,
        "hf_all_time": hf_all_time,
        "zenodo_total": zenodo_total,
        "zenodo_unique": zenodo_unique,
        "zenodo_weekly_delta": zenodo_weekly_delta,
        "combined_all_time": hf_all_time + zenodo_total,
    }

    by_date = {str(e.get("date")): e for e in entries if e.get("date")}
    by_date[date_str] = new_entry
    ordered = [by_date[k] for k in sorted(by_date)]

    stats_path.parent.mkdir(parents=True, exist_ok=True)
    payload: JsonDict = {
        "hf_dataset_id": HF_DATASET_ID,
        "zenodo_record_id": ZENODO_RECORD_ID,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "snapshots": ordered,
    }
    _ = stats_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return ordered


def render_download_chart(entries: list[JsonDict], out_path: Path, *, dark: bool) -> Path:
    """Render a compact 2-panel SVG chart (velocity + cumulative) for light or dark mode.

    :param entries: Ordered snapshot dictionaries from ``data/download_stats.json``.
    :param out_path: Destination SVG file path.
    :param dark: When ``True``, use dark-mode palette; otherwise use light-mode palette.
    """
    fg = "#f1f5f9" if dark else "#0f172a"
    muted = "#94a3b8" if dark else "#475569"
    grid = "#334155" if dark else "#e2e8f0"
    c_hf = "#60a5fa" if dark else "#2563eb"
    c_zen = "#2dd4bf" if dark else "#0d9488"
    c_tot = "#a78bfa" if dark else "#7c3aed"

    dates = [str(e.get("date", ""))[5:] for e in entries]
    x = list(range(len(dates)))
    hf_30d = [_as_int(e.get("hf_30d")) for e in entries]
    zen_delta = [_as_int(e.get("zenodo_weekly_delta")) for e in entries]
    hf_cum = [_as_int(e.get("hf_all_time")) for e in entries]
    zen_cum = [_as_int(e.get("zenodo_total")) for e in entries]
    combined = [_as_int(e.get("combined_all_time")) for e in entries]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.5, 3.6), dpi=150)
    fig.patch.set_alpha(0.0)

    for ax in (ax1, ax2):
        ax.set_facecolor("none")
        ax.tick_params(colors=muted, labelsize=8.5)
        ax.grid(True, axis="y", color=grid, linestyle="--", linewidth=0.7, alpha=0.8)
        for spine in ("top", "right"):
            ax.spines[spine].set_visible(False)
        for spine in ("bottom", "left"):
            ax.spines[spine].set_color(grid)
        ax.set_xticks(x)
        ax.set_xticklabels(dates, rotation=25 if len(dates) > 6 else 0, ha="right" if len(dates) > 6 else "center")

    ax1.plot(x, hf_30d, marker="o", linewidth=2, color=c_hf, label="HF (30d)")
    ax1.plot(x, zen_delta, marker="s", linewidth=2, color=c_zen, label="Zenodo (weekly Δ)")
    ax1.set_title("Recent Download Velocity", color=fg, fontsize=10.5, fontweight="bold", pad=10)
    ax1.legend(frameon=False, labelcolor=fg, fontsize=8.5, loc="upper left")

    ax2.plot(x, combined, marker="o", linewidth=2.2, color=c_tot, label="Combined Total")
    ax2.plot(x, hf_cum, marker="^", linewidth=1.6, linestyle="--", color=c_hf, label="HF All-Time")
    ax2.plot(x, zen_cum, marker="s", linewidth=1.6, linestyle="--", color=c_zen, label="Zenodo Total")
    ax2.set_title("Cumulative All-Time Downloads", color=fg, fontsize=10.5, fontweight="bold", pad=10)
    ax2.legend(frameon=False, labelcolor=fg, fontsize=8.5, loc="upper left")

    fig.tight_layout(pad=1.4)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, format="svg", transparent=True)
    plt.close(fig)
    return out_path


def update_readme_block(
    readme_path: Path,
    latest: JsonDict,
    *,
    light_svg_rel: str = "docs/downloads_light.svg",
    dark_svg_rel: str = "docs/downloads_dark.svg",
) -> None:
    """Update the ``DOWNLOAD_STATS`` marker block in ``README.md`` with dual-theme ``<picture>`` HTML.

    :param readme_path: Path to ``README.md``.
    :param latest: Most recent snapshot entry dictionary.
    :param light_svg_rel: Relative path to the light-mode SVG.
    :param dark_svg_rel: Relative path to the dark-mode SVG.
    """
    text = readme_path.read_text(encoding="utf-8")
    if STATS_START_MARKER not in text or STATS_END_MARKER not in text:
        raise ValueError(f"Missing {STATS_START_MARKER} / {STATS_END_MARKER} markers in {readme_path}")

    hf_30d = f"{_as_int(latest.get('hf_30d')):,}"
    hf_all = f"{_as_int(latest.get('hf_all_time')):,}"
    zen_wk = f"{_as_int(latest.get('zenodo_weekly_delta')):,} (wk Δ)"
    zen_tot = f"{_as_int(latest.get('zenodo_total')):,}"
    comb = f"**{_as_int(latest.get('combined_all_time')):,}**"
    dt = latest.get("date")

    block = "\n".join(
        [
            STATS_START_MARKER,
            '<p align="center">',
            "  <picture>",
            f'    <source media="(prefers-color-scheme: dark)" srcset="{dark_svg_rel}" />',
            f'    <source media="(prefers-color-scheme: light)" srcset="{light_svg_rel}" />',
            f'    <img alt="Dataset Downloads (Hugging Face & Zenodo)" src="{light_svg_rel}" />',
            "  </picture>",
            "</p>",
            "",
            "| Source | Recent / 30d | Cumulative All-Time | Updated |",
            "| :--- | ---: | ---: | :--- |",
            f"| Hugging Face (`theseus-warehouse`) | {hf_30d} | {hf_all} | {dt} |",
            f"| Zenodo (`25393776`) | {zen_wk} | {zen_tot} | {dt} |",
            f"| **Combined** | — | {comb} | {dt} |",
            STATS_END_MARKER,
        ]
    )

    before, rest = text.split(STATS_START_MARKER, 1)
    _, after = rest.split(STATS_END_MARKER, 1)
    _ = readme_path.write_text(before + block + after, encoding="utf-8")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for download stats update.

    :param argv: Optional argument list (defaults to ``sys.argv[1:]``).
    """
    parser = argparse.ArgumentParser(description="Update weekly Hugging Face & Zenodo download charts.")
    _ = parser.add_argument("--stats-file", type=Path, default=Path("data/download_stats.json"))
    _ = parser.add_argument("--light-svg", type=Path, default=Path("docs/downloads_light.svg"))
    _ = parser.add_argument("--dark-svg", type=Path, default=Path("docs/downloads_dark.svg"))
    _ = parser.add_argument("--readme", type=Path, default=Path("README.md"))
    _ = parser.add_argument("--hf-dataset", type=str, default=HF_DATASET_ID)
    _ = parser.add_argument("--zenodo-record", type=str, default=ZENODO_RECORD_ID)
    return parser.parse_args(argv)


def main() -> int:
    """Fetch stats, update JSON history, render light/dark SVGs, and update ``README.md``."""
    args = parse_args()
    hf_30d, hf_all = fetch_hf_stats(cast(str, args.hf_dataset))
    zen_total, zen_unique = fetch_zenodo_stats(cast(str, args.zenodo_record))
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    entries = update_stats_history(
        cast(Path, args.stats_file),
        date_str=today,
        hf_30d=hf_30d,
        hf_all_time=hf_all,
        zenodo_total=zen_total,
        zenodo_unique=zen_unique,
    )
    _ = render_download_chart(entries, cast(Path, args.light_svg), dark=False)
    _ = render_download_chart(entries, cast(Path, args.dark_svg), dark=True)
    update_readme_block(cast(Path, args.readme), entries[-1])

    print(
        f"[OK]   Updated download stats ({today}): "
        f"HF 30d={hf_30d}, HF all={hf_all}, Zenodo total={zen_total} (unique={zen_unique})."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

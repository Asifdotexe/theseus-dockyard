"""Unit tests for scripts/update_download_stats.py."""

from __future__ import annotations

from pathlib import Path

from scripts import update_download_stats


def test_fetch_hf_and_zenodo_stats() -> None:
    def fake_hf(url: str) -> dict[str, object]:
        assert "theseus-warehouse" in url
        return {"downloads": 120, "downloadsAllTime": 950}

    def fake_zen(url: str) -> dict[str, object]:
        assert "25393776" in url
        return {"stats": {"downloads": 310, "unique_downloads": 240}}

    assert update_download_stats.fetch_hf_stats(fetch_fn=fake_hf) == (120, 950)
    assert update_download_stats.fetch_zenodo_stats(fetch_fn=fake_zen) == (310, 240)


def test_update_stats_history_idempotent_and_monotonic(tmp_path: Path) -> None:
    stats_file = tmp_path / "download_stats.json"

    w1 = update_download_stats.update_stats_history(
        stats_file,
        date_str="2026-12-18",
        hf_30d=100,
        hf_all_time=500,
        zenodo_total=200,
        zenodo_unique=150,
    )
    assert len(w1) == 1
    assert w1[0]["combined_all_time"] == 700

    # Same-day re-run updates in place
    w1_again = update_download_stats.update_stats_history(
        stats_file,
        date_str="2026-12-18",
        hf_30d=110,
        hf_all_time=510,
        zenodo_total=205,
        zenodo_unique=155,
    )
    assert len(w1_again) == 1
    assert w1_again[0]["hf_30d"] == 110

    # Next week computes Zenodo weekly delta and preserves monotonicity if API dips to 0
    w2 = update_download_stats.update_stats_history(
        stats_file,
        date_str="2026-12-25",
        hf_30d=140,
        hf_all_time=0,
        zenodo_total=230,
        zenodo_unique=175,
    )
    assert len(w2) == 2
    assert w2[1]["hf_all_time"] == 510
    assert w2[1]["zenodo_weekly_delta"] == 25
    assert w2[1]["combined_all_time"] == 740


def test_render_dual_svgs_and_update_readme(tmp_path: Path) -> None:
    entries: list[dict[str, object]] = [
        {
            "date": "2026-12-18",
            "hf_30d": 100,
            "hf_all_time": 500,
            "zenodo_total": 200,
            "zenodo_unique": 150,
            "zenodo_weekly_delta": 200,
            "combined_all_time": 700,
        },
        {
            "date": "2026-12-25",
            "hf_30d": 140,
            "hf_all_time": 620,
            "zenodo_total": 245,
            "zenodo_unique": 185,
            "zenodo_weekly_delta": 45,
            "combined_all_time": 865,
        },
    ]

    light_svg = update_download_stats.render_download_chart(entries, tmp_path / "light.svg", dark=False)
    dark_svg = update_download_stats.render_download_chart(entries, tmp_path / "dark.svg", dark=True)
    assert "<svg" in light_svg.read_text(encoding="utf-8")
    assert "<svg" in dark_svg.read_text(encoding="utf-8")

    readme = tmp_path / "README.md"
    _ = readme.write_text(
        "Header\n\n<!-- DOWNLOAD_STATS_START -->\nold\n<!-- DOWNLOAD_STATS_END -->\n\nFooter\n",
        encoding="utf-8",
    )
    update_download_stats.update_readme_block(readme, entries[-1])
    updated = readme.read_text(encoding="utf-8")
    assert "Header" in updated and "Footer" in updated
    assert "prefers-color-scheme: dark" in updated
    assert "prefers-color-scheme: light" in updated
    assert "**865**" in updated

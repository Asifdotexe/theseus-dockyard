"""Shared SVG masthead banner renderer and XML validator for The Theseus Index."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET

_SVG_BLOCK_RE = re.compile(r"<svg\b[^>]*>.*?</svg>", re.DOTALL)


def render_theseus_banner_svg(
    *,
    eyebrow: str,
    title: str = "The Theseus Index",
    subtitle: str = "Empirical Data on Code Longevity, Half-Life & Churn",
    release_date: str,
    stats_badge: str = "",
    footer_right: str = "sayyedasif.com  ·  @Asifdotexe",
) -> str:
    """Render a responsive, publication-grade inline SVG masthead for Eleventy/Obsidian."""
    safe_eyebrow = html.escape(eyebrow, quote=True)
    safe_title = html.escape(title, quote=True)
    safe_subtitle = html.escape(subtitle, quote=True)
    safe_release = html.escape(f"PUBLISHED {release_date}", quote=True)
    safe_badge = html.escape(stats_badge, quote=True)
    safe_footer = html.escape(footer_right, quote=True)
    aria_label = html.escape(f"{title} — {eyebrow}", quote=True)

    title_size = 64 if len(title) <= 20 else 50
    title_y = 176 if len(title) <= 20 else 172

    badge_markup = ""
    if safe_badge:
        badge_markup = (
            '<g transform="translate(1140, 92)">'
            '<rect x="-250" y="-14" width="250" height="26" rx="13" fill="#EFF6FF" stroke="#BFDBFE" stroke-width="1"/>'
            '<text x="-125" y="3" text-anchor="middle" '
            "font-family=\"Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif\" "
            'font-size="11.5" font-weight="700" letter-spacing="1.2" fill="#1D4ED8">'
            f"{safe_badge}</text></g>"
        )

    tick_lines = []
    for idx in range(12):
        angle = idx * 30
        tick_lines.append(
            f'<line x1="0" y1="-94" x2="0" y2="-88" stroke="#9CA3AF" stroke-width="1.5" '
            f'transform="rotate({angle})"/>'
        )
    ticks_svg = "".join(tick_lines)

    # Emit without blank lines so CommonMark/Eleventy keeps the entire <svg> in a single HTML block.
    return "\n".join(
        [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 320" role="img" aria-label="{aria_label}" '
            + 'style="width:100%;max-width:100%;height:auto;display:block;margin:0 0 1.5rem 0;">',
            '  <rect width="1200" height="320" rx="8" fill="#FAFAFA" stroke="#E5E7EB" stroke-width="1.5"/>',
            '  <line x1="60" y1="34" x2="1140" y2="34" stroke="#111827" stroke-width="2.5"/>',
            '  <line x1="60" y1="40" x2="1140" y2="40" stroke="#D1D5DB" stroke-width="0.75"/>',
            '  <line x1="60" y1="280" x2="1140" y2="280" stroke="#D1D5DB" stroke-width="0.75"/>',
            '  <line x1="60" y1="286" x2="1140" y2="286" stroke="#111827" stroke-width="2.5"/>',
            '  <g transform="translate(175, 160)">',
            '    <circle cx="0" cy="0" r="88" fill="#FFFFFF" stroke="#111827" stroke-width="5"/>',
            '    <circle cx="0" cy="0" r="76" fill="none" stroke="#111827" stroke-width="2.5"/>',
            f"    {ticks_svg}",
            '    <g transform="translate(-58, -54) scale(0.9)">',
            '      <rect x="57" y="4" width="11" height="84" fill="#111827"/>',
            '      <polygon points="36,12 52,12 36,38 52,64 36,64 20,38" fill="#111827"/>',
            '      <polygon points="58,12 74,12 58,38 74,64 58,64 42,38" fill="#111827"/>',
            '      <polygon points="80,12 96,12 80,38 96,64 80,64 64,38" fill="#111827"/>',
            '      <rect x="30" y="72" width="19" height="16" fill="#111827"/>',
            '      <rect x="54" y="72" width="19" height="16" fill="#111827"/>',
            '      <rect x="78" y="72" width="19" height="16" fill="#111827"/>',
            '      <polygon points="6,84 22,52 32,52 24,70 28,96 20,108" fill="#111827"/>',
            '      <polygon points="104,52 122,52 122,64 114,64 120,84 102,108 92,108 106,84 96,74 104,64" '
            'fill="#111827"/>',
            '      <polygon points="28,96 48,96 42,108 22,108" fill="#111827"/>',
            '      <polygon points="52,96 72,96 66,108 46,108" fill="#111827"/>',
            '      <polygon points="76,96 96,96 90,108 70,108" fill="#111827"/>',
            "    </g>",
            "  </g>",
            '  <line x1="305" y1="78" x2="305" y2="242" stroke="#D1D5DB" stroke-width="1.5"/>',
            '  <rect x="345" y="92" width="28" height="3" rx="1.5" fill="#2563EB"/>',
            '  <text x="383" y="98" '
            "font-family=\"Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif\" "
            'font-size="13.5" font-weight="700" letter-spacing="2.8" fill="#374151">'
            f"{safe_eyebrow}</text>",
            f"  {badge_markup}" if badge_markup else '  <g id="no-badge"/>',
            f'  <text x="345" y="{title_y}" '
            "font-family=\"Georgia, 'Times New Roman', serif\" "
            f'font-size="{title_size}" font-weight="700" letter-spacing="-1" fill="#0A0A0A">'
            f"{safe_title}</text>",
            '  <text x="345" y="218" '
            "font-family=\"Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif\" "
            'font-size="21" font-weight="400" fill="#4B5563">'
            f"{safe_subtitle}</text>",
            '  <text x="345" y="262" '
            "font-family=\"Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif\" "
            'font-size="12.5" font-weight="600" letter-spacing="1.4" fill="#6B7280">'
            f"{safe_release}</text>",
            '  <text x="1140" y="262" text-anchor="end" '
            "font-family=\"Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif\" "
            'font-size="13.5" font-weight="500" fill="#6B7280">'
            f"{safe_footer}</text>",
            "</svg>",
        ]
    )


def validate_banner_svg(markdown_text: str, expected_title: str, expected_eyebrow: str) -> None:
    """Validate that the embedded inline SVG banner is well-formed XML and carries current release text."""
    match = _SVG_BLOCK_RE.search(markdown_text)
    if match is None:
        raise ValueError("Report integrity check failed: missing inline <svg> masthead banner")
    svg_text = match.group(0)
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError as exc:
        raise ValueError(f"Report integrity check failed: invalid inline <svg> XML ({exc})") from exc
    if not root.tag.endswith("svg"):
        raise ValueError("Report integrity check failed: root banner element is not <svg>")
    if expected_title not in svg_text:
        raise ValueError(f"Report integrity check failed: banner missing title '{expected_title}'")
    if expected_eyebrow not in svg_text:
        raise ValueError(f"Report integrity check failed: banner missing eyebrow '{expected_eyebrow}'")

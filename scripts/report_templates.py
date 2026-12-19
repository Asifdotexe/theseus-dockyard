"""Strict, zero-dependency Markdown template renderer for report generation."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")


def render_markdown_template(template_path: Path, context: Mapping[str, object]) -> str:
    """Render a Markdown template with ``{{key}}`` placeholders.

    Leaves LaTeX braces (``$p_{\\text{adj}}$``) and Eleventy Liquid tags
    (``{% sidenote ... %}``) untouched, and fails fast if any placeholder in
    the template is missing from ``context`` or resolves to ``None``.
    """
    template_text = template_path.read_text(encoding="utf-8")
    keys = {match.group(1) for match in _PLACEHOLDER_RE.finditer(template_text)}
    missing = sorted(key for key in keys if key not in context or context[key] is None)
    if missing:
        raise ValueError(f"Missing template context keys for {template_path.name}: {', '.join(missing)}")

    rendered = _PLACEHOLDER_RE.sub(lambda match: str(context[match.group(1)]), template_text)
    rendered = re.sub(r"\n{3,}", "\n\n", rendered)
    leftover = sorted({match.group(1) for match in _PLACEHOLDER_RE.finditer(rendered)})
    if leftover:
        raise ValueError(f"Unresolved template placeholders in {template_path.name}: {', '.join(leftover)}")
    return rendered.rstrip("\n") + "\n"

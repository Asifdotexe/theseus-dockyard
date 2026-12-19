"""Unit tests for scripts/report_templates.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import report_templates


def test_render_markdown_template_preserves_latex_and_sidenotes(tmp_path: Path) -> None:
    tpl = tmp_path / "sample.md"
    tpl.write_text(
        "# {{title}}\n\n"
        'Value: {{metric}} {% sidenote "s1" %}Note with $p_{\\text{adj}} < 0.0001$.{% endsidenote %}\n\n'
        "{{optional_block}}\n\n"
        "End.\n",
        encoding="utf-8",
    )
    rendered = report_templates.render_markdown_template(
        tpl,
        {
            "title": "The Theseus Index",
            "metric": "42%",
            "optional_block": "",
        },
    )
    assert "# The Theseus Index" in rendered
    assert '{% sidenote "s1" %}Note with $p_{\\text{adj}} < 0.0001$.{% endsidenote %}' in rendered
    assert "\n\n\n" not in rendered
    assert rendered.endswith("End.\n")


def test_render_markdown_template_fails_on_missing_or_none_key(tmp_path: Path) -> None:
    tpl = tmp_path / "missing.md"
    tpl.write_text("Hello {{name}} ({{year}})\n", encoding="utf-8")

    with pytest.raises(ValueError, match="year"):
        _ = report_templates.render_markdown_template(tpl, {"name": "Theseus"})

    with pytest.raises(ValueError, match="year"):
        _ = report_templates.render_markdown_template(tpl, {"name": "Theseus", "year": None})

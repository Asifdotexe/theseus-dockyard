"""Contract tests for GitHub Actions workflows (SHA-256 repository compatibility)."""

from __future__ import annotations

from pathlib import Path

WORKFLOWS_DIR = Path(".github/workflows")


def test_all_workflows_avoid_sha1_actions_checkout() -> None:
    """Every workflow must use SHA-256-safe git clone instead of actions/checkout."""
    workflow_files = sorted(WORKFLOWS_DIR.glob("*.yml")) + sorted(WORKFLOWS_DIR.glob("*.yaml"))
    assert workflow_files, "Expected at least one workflow file in .github/workflows"

    offenders: list[str] = []
    missing_clone: list[str] = []
    for wf in workflow_files:
        text = wf.read_text(encoding="utf-8")
        if "actions/checkout" in text:
            offenders.append(wf.name)
        if "git clone" not in text:
            missing_clone.append(wf.name)

    assert not offenders, f"SHA-1 actions/checkout found in: {offenders}"
    assert not missing_clone, f"Expected SHA-256 git clone checkout in: {missing_clone}"

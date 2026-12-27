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


def test_ingest_workflow_is_fault_tolerant_on_partial_batch_failure() -> None:
    """Delta blame must tolerate single-repo failures while halting if zero repos complete."""
    text = (WORKFLOWS_DIR / "ingest_repo_requests.yml").read_text(encoding="utf-8")
    assert "--timeout-sec 3600" in text
    assert "$EXTRA_ARGS || true" in text
    assert "0 repositories completed in delta blame batch" in text
    assert "build_corpus.write_outputs(pathlib.Path('warehouse/delta')" in text


def test_update_downloads_targets_are_not_gitignored() -> None:
    """Files committed by update_downloads.yml must not be ignored by .gitignore."""
    import subprocess

    for paths, expected_rc in (
        (["data/download_stats.json", "docs/downloads_light.svg", "docs/downloads_dark.svg", "README.md"], 1),
        (["data/theseus-dockyard"], 0),
    ):
        res = subprocess.run(["git", "check-ignore", "--", *paths], capture_output=True, text=True, check=False)
        assert res.returncode == expected_rc, res.stdout.strip()

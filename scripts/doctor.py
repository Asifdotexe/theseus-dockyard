"""Verify local toolchain, Rust engine binary, DuckDB, and GitHub rate limit."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import load_dotenv


def check_command(command_name: str, arguments: list[str]) -> bool:
    """Verify that a CLI command is available on PATH and exits cleanly.

    :param command_name: Executable name to look up on PATH.
    :param arguments: Arguments passed to the command (for example ``["--version"]``).
    """
    executable_path = shutil.which(command_name)
    if not executable_path:
        print(f"[FAIL] {command_name} not found in PATH")
        return False
    command_result = subprocess.run([executable_path, *arguments], capture_output=True, text=True)
    if command_result.returncode != 0:
        print(f"[FAIL] {command_name} {' '.join(arguments)} exited {command_result.returncode}")
        return False
    first_output_line = (command_result.stdout or command_result.stderr).strip().splitlines()[0]
    print(f"[OK]   {command_name}: {first_output_line}")
    return True


def check_engine_binary() -> bool:
    """Check that the compiled ``theseus-engine`` release binary exists."""
    binary_name = "theseus-engine.exe" if os.name == "nt" else "theseus-engine"
    engine_binary_path = Path("engine/target/release") / binary_name
    if not engine_binary_path.exists():
        print(f"[FAIL] Rust engine binary missing at {engine_binary_path} (run `just setup`)")
        return False
    print(f"[OK]   rust engine: {engine_binary_path}")
    return True


def check_duckdb() -> bool:
    """Verify that the embedded ``duckdb`` package can be imported and queried."""
    try:
        import duckdb
    except ImportError as import_error:
        print(f"[FAIL] duckdb import failed: {import_error}")
        return False

    try:
        duckdb.connect().execute("SELECT 1").fetchone()
        print(f"[OK]   duckdb: {duckdb.__version__}")
        return True
    except duckdb.Error as db_error:
        print(f"[FAIL] duckdb query failed: {db_error}")
        return False


def check_github_token() -> None:
    """Check GitHub API rate-limit status when ``GITHUB_TOKEN`` is configured."""
    github_token = os.getenv("GITHUB_TOKEN", "").strip()
    if not github_token:
        print("[WARN] GITHUB_TOKEN not set in environment or .env (skipping rate-limit check)")
        return

    rate_limit_request = urllib.request.Request(
        "https://api.github.com/rate_limit",
        headers={
            "Authorization": f"Bearer {github_token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "theseus-dockyard-doctor",
        },
    )
    try:
        with urllib.request.urlopen(rate_limit_request, timeout=10) as response:
            rate_limit_payload = json.loads(response.read().decode("utf-8"))
        core_quota = rate_limit_payload.get("resources", {}).get("core", {})
        graphql_quota = rate_limit_payload.get("resources", {}).get("graphql", {})
        print(
            f"[OK]   github api: core {core_quota.get('remaining')}/{core_quota.get('limit')}, "
            f"graphql {graphql_quota.get('remaining')}/{graphql_quota.get('limit')}"
        )
    except urllib.error.URLError as network_error:
        print(f"[WARN] github api check failed: {network_error}")


def main() -> int:
    """Run all local environment checks and return an exit status code."""
    load_dotenv()
    check_results = [
        check_command("git", ["--version"]),
        check_command("cargo", ["--version"]),
        check_command("uv", ["--version"]),
        check_engine_binary(),
        check_duckdb(),
    ]
    check_github_token()
    return 0 if all(check_results) else 1


if __name__ == "__main__":
    sys.exit(main())

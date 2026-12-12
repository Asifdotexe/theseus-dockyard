"""Unit tests for scripts/doctor.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import doctor


def test_check_engine_binary_missing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert doctor.check_engine_binary() is False


def test_check_engine_binary_present(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    exe = "theseus-engine.exe" if doctor.os.name == "nt" else "theseus-engine"
    bin_path = tmp_path / "engine" / "target" / "release" / exe
    bin_path.parent.mkdir(parents=True)
    bin_path.write_bytes(b"")
    assert doctor.check_engine_binary() is True


def test_check_duckdb() -> None:
    assert doctor.check_duckdb() is True


def test_check_github_token_unset(monkeypatch, capsys) -> None:
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    doctor.check_github_token()
    out = capsys.readouterr().out
    assert "GITHUB_TOKEN not set" in out


@pytest.mark.parametrize(("engine_ok", "expected"), [(False, 1), (True, 0)])
def test_main_exit_code(monkeypatch, engine_ok: bool, expected: int) -> None:
    monkeypatch.setattr(doctor, "load_dotenv", lambda: None)
    monkeypatch.setattr(doctor, "check_command", lambda *_a: True)
    monkeypatch.setattr(doctor, "check_engine_binary", lambda: engine_ok)
    monkeypatch.setattr(doctor, "check_duckdb", lambda: True)
    monkeypatch.setattr(doctor, "check_github_token", lambda: None)
    assert doctor.main() == expected

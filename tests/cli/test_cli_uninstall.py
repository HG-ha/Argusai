from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from argusai.cli.commands import uninstall as command
from argusai.cli.locale import set_locale
from argusai.cli.main import _register_commands, app

_register_commands()
runner = CliRunner()


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    from argusai.core import paths

    set_locale("en")
    monkeypatch.setattr(paths, "_app_root_for_name", lambda name: tmp_path / "user-settings" / name)


def _package(root: Path, version: str, platform: str) -> Path:
    binary = "ArgusAI-shell.exe" if platform.startswith("win-") else "ArgusAI-shell"
    path = root / version / platform / binary
    path.parent.mkdir(parents=True)
    path.write_bytes(b"test fixture")
    return path


def _windows_launcher(executable: Path, root: Path) -> Path:
    launcher = root / "bin" / "argusai.cmd"
    launcher.parent.mkdir()
    target = str(executable).replace("%", "%%")
    launcher.write_text(f'@echo off\nchcp 65001 >nul\nrem ArgusAI managed CLI launcher\n"{target}" %*\n', encoding="utf-8")
    return launcher


def test_preview_lists_only_managed_program_paths(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "CLI % tools"
    old = _package(root, "0.1.15", "win-x64")
    current = _package(root, "0.1.16", "win-arm64")
    launcher = _windows_launcher(current, root)
    unrelated = root / "0.1.16" / "notes"
    unrelated.write_text("keep", encoding="utf-8")
    monkeypatch.setattr(command, "_current_plan", lambda: command._plan(current, "win32"))

    result = runner.invoke(app, ["uninstall", "--dry-run", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"ok": True, "status": "preview",
                                        "paths": [str(launcher), str(old.parent), str(current.parent)]}
    assert launcher.exists() and current.exists() and old.exists()
    assert unrelated.read_text(encoding="utf-8") == "keep"


def test_refuses_to_remove_configuration_or_data_inside_any_release(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    old = _package(root, "0.1.15", "win-x64")
    current = _package(root, "0.1.16", "win-x64")
    launcher = _windows_launcher(current, root)
    user_data = old.parent / "relocated-data"
    user_data.mkdir()
    monkeypatch.setattr(command, "_protected_paths", lambda: {user_data})
    monkeypatch.setattr(command, "_current_plan", lambda: command._plan(current, "win32"))

    result = runner.invoke(app, ["uninstall", "--yes", "--json"])

    assert result.exit_code == 1
    assert "User data is inside" in json.loads(result.stdout)["error"]
    assert user_data.is_dir() and launcher.exists()


def test_looks_up_data_without_rewriting_settings(tmp_path, monkeypatch):
    from argusai.core import paths

    monkeypatch.setattr(paths, "_app_root_for_name", lambda name: tmp_path / name)
    root = tmp_path / "ArgusAI"
    root.mkdir()
    data_root = tmp_path / "elsewhere"
    raw = json.dumps({"data_root": str(data_root), "ai": {"enabled": True}})
    settings = root / "settings.json"
    settings.write_text(raw, encoding="utf-8")

    assert data_root.resolve() in command._protected_paths()
    assert settings.read_text(encoding="utf-8") == raw
    assert not paths.legacy_app_root().exists()


def test_unrelated_windows_launcher_is_untouched(tmp_path):
    root = tmp_path.resolve()
    current = _package(root, "0.1.16", "win-x64")
    launcher = _windows_launcher(current, root)
    launcher.write_text('rem ArgusAI managed CLI launcher\n"custom-tool.exe" %*\n', encoding="utf-8")

    with pytest.raises(ValueError, match="official installer"):
        command._plan(current, "win32")
    assert launcher.exists() and current.exists()


def test_noninteractive_removal_requires_explicit_confirmation(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    current = _package(root, "0.1.16", "win-x64")
    launcher = _windows_launcher(current, root)
    monkeypatch.setattr(command, "_current_plan", lambda: command._plan(current, "win32"))

    result = runner.invoke(app, ["uninstall", "--json"])

    assert result.exit_code == 1
    assert "--yes" in json.loads(result.stdout)["error"]
    assert launcher.exists() and current.exists()


def test_uninstall_from_source_preserves_the_python_environment():
    result = runner.invoke(app, ["uninstall", "--yes", "--json"])
    assert result.exit_code == 1
    assert "original package manager" in json.loads(result.stdout)["error"]


@pytest.mark.parametrize("platform,package_platform", [("linux", "linux-x64"), ("darwin", "macos-arm64")])
def test_posix_uninstall_keeps_shared_bin_and_data(tmp_path, platform, package_platform):
    prefix = tmp_path.resolve()
    root = prefix / "share" / "argusai" / "cli"
    current = _package(root, "0.1.16", package_platform)
    old = _package(root, "0.1.15", package_platform)
    data = root.parent / "data"
    data.mkdir()
    (data / "session.json").write_bytes(b"saved session")
    launcher = prefix / "bin" / "argusai"
    launcher.parent.mkdir()
    other_tool = launcher.parent / "other-tool"
    other_tool.touch()
    try:
        launcher.symlink_to(current)
    except OSError as exc:
        pytest.skip(f"This account cannot create symlinks: {exc}")

    command._uninstall_posix(command._plan(current, platform))

    assert not os.path.lexists(launcher) and not current.exists() and not old.exists()
    assert other_tool.exists()
    assert (data / "session.json").read_bytes() == b"saved session"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell handoff")
def test_windows_helper_removes_fixture_after_the_command_exits(tmp_path):
    root = tmp_path.resolve()
    current = _package(root, "0.1.16", "win-x64")
    launcher = _windows_launcher(current, root)
    unrelated = launcher.parent / "other-tool.cmd"
    unrelated.touch()  # This fake bin is not on PATH and the helper must leave it alone.
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from argusai.cli.commands import uninstall as command\n"
        "command._protected_paths = set\n"
        "print(command._schedule_windows(command._plan(Path(sys.argv[1]), 'win32')))\n"
    )
    result = subprocess.run([sys.executable, "-c", script, str(current)], check=True,
                            timeout=15, capture_output=True, text=True, encoding="utf-8")
    receipt = Path(result.stdout.strip())
    deadline = time.monotonic() + 15
    while not receipt.exists() and time.monotonic() < deadline:
        time.sleep(0.05)

    assert json.loads(receipt.read_text(encoding="utf-8-sig")) == {"ok": True, "status": "removed"}
    assert not launcher.exists() and not current.exists()
    assert unrelated.exists()

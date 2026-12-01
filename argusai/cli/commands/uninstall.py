"""Remove release packages installed by the official CLI installer."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import typer
from rich.text import Text

from argusai.cli.locale import label
from argusai.cli.ui import emit_result, get_console, json_mode, set_json_mode

_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_PLATFORMS = {
    "win32": {"win-x64", "win-arm64"},
    "darwin": {"macos-arm64"},
    "linux": {"linux-x64", "linux-arm64"},
}


@dataclass(frozen=True)
class UninstallPlan:
    launcher: Path
    target: Path
    packages: tuple[Path, ...]
    windows: bool


def _linked(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _regular(path: Path, *, directory: bool = False) -> bool:
    try:
        return not _linked(path) and (path.is_dir() if directory else path.is_file())
    except FileNotFoundError:
        return False


def _protected_paths() -> set[Path]:
    # Read the settings directly. A preview must not initialize, migrate or
    # recover settings as a side effect of asking where user data lives.
    from argusai.core.paths import _app_root_for_name, legacy_app_root

    roots = {_app_root_for_name("ArgusAI"), legacy_app_root()}
    paths = {root.resolve() for root in roots}
    for root in roots:
        settings = root / "settings.json"
        backups = tuple(root.glob("settings.json.bak.*"))
        for path in (settings, *backups):
            if not path.is_file():
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8-sig"))
                if not isinstance(raw, dict):
                    raise ValueError("expected a settings object")
            except (OSError, ValueError) as exc:
                raise ValueError(label("uninstall_settings_unreadable", path=path)) from exc
            for key in ("data_root", "tasks_dir", "sessions_dir", "poc_pages_dir",
                        "knowledge_base_dir", "reverse_jobs_dir"):
                if isinstance(raw.get(key), str) and raw[key].strip():
                    paths.add(Path(raw[key]).expanduser().resolve())
    return paths


def _launcher_target(launcher: Path, windows: bool) -> Path:
    if not windows:
        if not launcher.is_symlink() or not (target := launcher.readlink()).is_absolute():
            raise ValueError(label("uninstall_unsupported"))
        return launcher.resolve(strict=True)
    if not _regular(launcher):
        raise ValueError(label("uninstall_unsupported"))
    lines = launcher.read_text(encoding="utf-8-sig").splitlines()
    target = re.fullmatch(r'"([^"\r\n]+)" %\*', lines[-1]) if lines else None
    if not target or lines[:-1] != ["@echo off", "chcp 65001 >nul", "rem ArgusAI managed CLI launcher"]:
        raise ValueError(label("uninstall_unsupported"))
    encoded = target.group(1)
    decoded = encoded.replace("%%", "%")
    if decoded.replace("%", "%%") != encoded or not Path(decoded).is_absolute():
        raise ValueError(label("uninstall_unsupported"))
    return Path(decoded).resolve(strict=True)


def _plan(executable: Path, platform: str) -> UninstallPlan:
    windows = platform == "win32"
    platforms = _PLATFORMS.get(platform, set())
    binary = "ArgusAI-shell.exe" if windows else "ArgusAI-shell"
    if len(executable.parents) < 3 or executable.name != binary:
        raise ValueError(label("uninstall_unsupported"))
    package, version, root = executable.parents[:3]
    if (package.name not in platforms or not _VERSION.fullmatch(version.name)
            or root.resolve() != root or not _regular(executable)
            or not all(_regular(path, directory=True) for path in (package, version, root))):
        raise ValueError(label("uninstall_unsupported"))

    if windows:
        prefix = root
    else:
        if len(root.parents) < 3 or root.parts[-3:] != ("share", "argusai", "cli"):
            raise ValueError(label("uninstall_unsupported"))
        prefix = root.parents[2]
    bin_dir = prefix / "bin"
    if not _regular(bin_dir, directory=True):
        raise ValueError(label("uninstall_unsupported"))
    launcher = bin_dir / ("argusai.cmd" if windows else "argusai")
    target = _launcher_target(launcher, windows)
    packages = []
    for child in sorted(root.iterdir()):
        if not _VERSION.fullmatch(child.name) or not _regular(child, directory=True):
            continue
        for name in sorted(platforms):
            folder = child / name
            if _regular(folder, directory=True) and _regular(folder / binary):
                packages.append(folder)
    if target not in {folder / binary for folder in packages}:
        raise ValueError(label("uninstall_unsupported"))
    protected = _protected_paths()
    for folder in packages:
        if (any(path.is_relative_to(folder) for path in protected)
                or any(os.path.lexists(folder / name) for name in ("data", "config", "settings.json"))):
            raise ValueError(label("uninstall_data_inside", path=folder))
    return UninstallPlan(launcher, target, tuple(packages), windows)


def _current_plan() -> UninstallPlan:
    from argusai.core.infra.runtime_exec import frozen_self_executable, is_frozen_runtime

    if not is_frozen_runtime():
        raise ValueError(label("uninstall_unsupported"))
    return _plan(Path(frozen_self_executable()), sys.platform)


def _staging_pairs(plan: UninstallPlan) -> list[tuple[Path, Path]]:
    return [(package, package.with_name(f".argusai-uninstall-{uuid4().hex}")) for package in plan.packages]


def _uninstall_posix(plan: UninstallPlan) -> None:
    if _launcher_target(plan.launcher, False) != plan.target:
        raise ValueError(label("uninstall_launcher_changed"))
    link = plan.launcher.readlink()
    moved = []
    try:
        for source, staged in _staging_pairs(plan):
            if not _regular(source, directory=True) or source.resolve() != source:
                raise ValueError(label("uninstall_launcher_changed"))
            source.rename(staged)
            moved.append((source, staged))
        if plan.launcher.readlink() != link:
            raise ValueError(label("uninstall_launcher_changed"))
        plan.launcher.unlink()
    except (OSError, ValueError):
        for source, staged in reversed(moved):
            staged.rename(source)
        raise
    for source, staged in moved:
        try:
            shutil.rmtree(staged)
        except OSError as exc:
            raise OSError(label("uninstall_cleanup_failed", path=staged)) from exc
        try:
            source.parent.rmdir()
        except OSError:
            pass  # Other platform files or another edition may share the parent.


_WINDOWS_UNINSTALL = r"""
$ErrorActionPreference = 'Stop'
function Write-Receipt($data) {
    $temporary = $plan.receipt + '.tmp'
    $data | ConvertTo-Json | Set-Content -LiteralPath $temporary -Encoding UTF8
    [IO.File]::Move($temporary, $plan.receipt)
}
function Assert-RegularAncestors([string] $path) {
    $parentDir = [IO.DirectoryInfo]::new($path).Parent
    while ($parentDir) {
        if ($parentDir.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw ('Refusing to traverse a reparse point: ' + $parentDir.FullName)
        }
        $parentDir = $parentDir.Parent
    }
}
function Assert-Launcher {
    Assert-RegularAncestors $plan.launcher
    $launcher = Get-Item -LiteralPath $plan.launcher -Force
    if ($launcher.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'The CLI launcher changed. Run uninstall again to check the new installation.'
    }
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($algorithm.ComputeHash([IO.File]::ReadAllBytes($plan.launcher))).Replace('-', '') }
    finally { $algorithm.Dispose() }
    if ($hash -ine $plan.launcherHash) {
        throw 'The CLI launcher changed. Run uninstall again to check the new installation.'
    }
}
function Assert-RegularTree([string] $path) {
    $pending = [Collections.Generic.Stack[string]]::new()
    $pending.Push($path)
    while ($pending.Count) {
        $node = Get-Item -LiteralPath ($pending.Pop()) -Force
        if ($node.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw ('Refusing to traverse a reparse point: ' + $node.FullName)
        }
        if ($node.PSIsContainer) {
            foreach ($child in [IO.Directory]::EnumerateFileSystemEntries($node.FullName)) { $pending.Push($child) }
        }
    }
}
$moved = @()
$removed = $false
try {
    $parent = Get-Process -Id $plan.pid -ErrorAction SilentlyContinue
    if ($parent -and -not $parent.WaitForExit(30000)) { throw 'ArgusAI CLI did not exit.' }
    Assert-Launcher
    foreach ($pair in $plan.pairs) {
        Assert-RegularAncestors $pair.source
        Assert-RegularTree $pair.source
    }
    foreach ($running in @(Get-Process -Name 'ArgusAI-shell' -ErrorAction SilentlyContinue)) {
        foreach ($pair in $plan.pairs) {
            if (!$running.Path -or $running.Path -ieq [IO.Path]::Combine($pair.source, 'ArgusAI-shell.exe')) {
                throw 'Close the remaining ArgusAI CLI processes and stop its host service before uninstalling.'
            }
        }
    }
    foreach ($pair in $plan.pairs) {
        [IO.Directory]::Move($pair.source, $pair.staged)
        $moved += $pair
    }
    Assert-Launcher
    [IO.File]::Delete($plan.launcher)
    $removed = $true
    foreach ($pair in $moved) {
        [IO.Directory]::Delete($pair.staged, $true)
        $version = [IO.Directory]::GetParent($pair.source)
        if ($version.Exists -and -not @(Get-ChildItem -LiteralPath $version.FullName -Force).Count) {
            [IO.Directory]::Delete($version.FullName, $false)
        }
    }
    $bin = [IO.Path]::GetDirectoryName($plan.launcher)
    if (-not @(Get-ChildItem -LiteralPath $bin -Force).Count) {
        $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
        if ($userPath) {
            $kept = @($userPath.Split(';') | Where-Object { $_.Trim().Trim('"').TrimEnd([char[]]@('\', '/')) -ine $bin })
            $newPath = $kept -join ';'
            if ($newPath -cne $userPath) { [Environment]::SetEnvironmentVariable('Path', $newPath, 'User') }
        }
    }
    Write-Receipt @{ok=$true; status='removed'}
} catch {
    $message = $_.Exception.Message
    if (!$removed) {
        for ($i = $moved.Count - 1; $i -ge 0; $i--) {
            try { [IO.Directory]::Move($moved[$i].staged, $moved[$i].source) }
            catch { $message += '; rollback: ' + $_.Exception.Message }
        }
    }
    Write-Receipt @{ok=$false; status='error'; error=$message}
    exit 1
}
"""


def _schedule_windows(plan: UninstallPlan) -> Path:
    receipt = Path(tempfile.mkdtemp(prefix="argusai-cli-uninstall-")) / "result.json"
    arguments = {
        "pid": os.getpid(), "launcher": str(plan.launcher), "receipt": str(receipt),
        "launcherHash": hashlib.sha256(plan.launcher.read_bytes()).hexdigest(),
        "pairs": [{"source": str(source), "staged": str(staged)} for source, staged in _staging_pairs(plan)],
    }
    payload = base64.b64encode(json.dumps(arguments).encode("utf-8")).decode("ascii")
    script = (
        f"$plan = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload}')) | ConvertFrom-Json\n"
        + _WINDOWS_UNINSTALL
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.Popen(
        [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        cwd=receipt.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
    )
    return receipt


def _show(result: dict, message: str) -> None:
    if json_mode():
        emit_result(result)
    else:
        get_console().print(Text(message))


def uninstall(
    dry_run: bool = typer.Option(False, "--dry-run", help="List the managed CLI paths that would be removed."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm removal without prompting."),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Uninstall the official CLI package and keep user data."""
    set_json_mode(bool(json_out or json_mode()))
    try:
        plan = _current_plan()
        paths = [str(plan.launcher), *(str(package) for package in plan.packages)]
        detail = "\n".join([label("uninstall_paths"), *paths, label("uninstall_service_hint")])
        if dry_run:
            _show({"ok": True, "status": "preview", "paths": paths}, detail)
            return
        if not yes:
            if json_mode() or not sys.stdin.isatty():
                raise ValueError(label("uninstall_requires_confirmation"))
            get_console().print(Text(detail))
            if not typer.confirm(label("uninstall_confirm")):
                _show({"ok": False, "status": "cancelled"}, label("uninstall_cancelled"))
                raise typer.Exit(1)
        if _current_plan() != plan:
            raise ValueError(label("uninstall_launcher_changed"))
        if plan.windows:
            receipt = _schedule_windows(plan)
            _show({"ok": True, "status": "scheduled", "receipt": str(receipt), "paths": paths},
                  label("uninstall_scheduled", path=receipt))
        else:
            _uninstall_posix(plan)
            _show({"ok": True, "status": "removed", "paths": paths}, label("uninstall_removed"))
    except (OSError, ValueError) as exc:
        _show({"ok": False, "status": "error", "error": str(exc)}, str(exc))
        raise typer.Exit(1) from exc

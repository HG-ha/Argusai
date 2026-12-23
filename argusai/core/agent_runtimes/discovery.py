"""Read-only PATH discovery for configured assistant runtimes."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

from argusai.core.paths import is_explicit_absolute

from .config import runtime_configs
from .models import AgentRuntimeConfig, AgentRuntimeProbe


def _nvm_version_sort_key(path: Path) -> tuple[tuple[int, ...], int, str]:
    """Parse an nvm node dir name so semver ordering puts v22.x ahead of v9.x."""
    name = path.name.lstrip("vV")
    core = name.split("-", 1)[0].split("+", 1)[0]
    parts: list[int] = []
    for piece in core.split("."):
        if piece.isdigit():
            parts.append(int(piece))
        else:
            break
    is_release = 0 if "-" in name else 1
    return (tuple(parts), is_release, path.name)


def _normalize_command_path(path: str | Path) -> str:
    """Keep symlink paths unresolved so Volta/asdf/mise shims preserve argv[0]."""
    raw = str(Path(path).expanduser())
    return raw if os.path.isabs(raw) else os.path.abspath(raw)


def _candidate_runtime_bin_dirs() -> list[Path]:
    """Return common user and package-manager bin dirs missing from GUI PATH."""
    try:
        home: Path | None = Path.home()
    except (RuntimeError, OSError):
        home = None
    if os.name == "nt":
        candidates: list[Path] = []
        if home is not None:
            candidates.extend([home / ".local" / "bin", home / ".cargo" / "bin", home / ".bun" / "bin"])
        appdata = os.environ.get("APPDATA", "").strip()
        if appdata:
            candidates.append(Path(appdata) / "npm")
        return candidates

    candidates = []
    if home is not None:
        candidates.extend([
            home / ".local" / "bin",
            home / ".gemini" / "antigravity" / "bin",
            home / ".opencode" / "bin",
            home / ".kimi" / "bin",
            home / ".npm-global" / "bin",
            home / ".pnpm-home",
            home / ".local" / "share" / "pnpm",
            home / ".volta" / "bin",
            home / ".asdf" / "shims",
            home / ".mise" / "shims",
            home / ".local" / "share" / "mise" / "shims",
            home / ".cargo" / "bin",
            home / ".bun" / "bin",
            home / "go" / "bin",
        ])
    if sys.platform == "darwin":
        if home is not None:
            candidates.extend([
                home / "Library" / "Application Support" / "Antigravity" / "bin",
                home / "Library" / "pnpm",
            ])
        candidates.extend([
            Path("/opt/homebrew/bin"),
            Path("/opt/homebrew/sbin"),
        ])
    candidates.extend([Path("/usr/local/bin"), Path("/usr/local/sbin")])

    if home is not None:
        nvm_versions = home / ".nvm" / "versions" / "node"
        if nvm_versions.is_dir():
            try:
                for version_dir in sorted(nvm_versions.iterdir(), key=_nvm_version_sort_key, reverse=True):
                    candidates.append(version_dir / "bin")
            except OSError:
                pass
    return candidates


def effective_runtime_path(path_env: str | None = None) -> str:
    """Return PATH augmented with standard user bin dirs when not overridden.

    macOS GUI apps launched via Finder/Dock/Spotlight inherit a minimal PATH
    (typically ``/usr/bin:/bin:/usr/sbin:/sbin``) without ``~/.local/bin`` or
    Homebrew paths. Explicit ``path_env`` overrides are returned unchanged so
    callers and tests stay deterministic. No shell subprocess is spawned.
    """
    if path_env is not None:
        return path_env
    parts: list[str] = []
    seen: set[str] = set()
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        cleaned = entry.strip()
        if cleaned and cleaned not in seen:
            parts.append(cleaned)
            seen.add(cleaned)
    for directory in _candidate_runtime_bin_dirs():
        try:
            if not directory.is_dir():
                continue
        except OSError:
            continue
        text = str(directory)
        if text not in seen:
            parts.append(text)
            seen.add(text)
    return os.pathsep.join(parts)


def probe_agent_runtime(
    runtime: AgentRuntimeConfig,
    *,
    path_env: str | None = None,
) -> AgentRuntimeProbe:
    """Resolve one runtime command without starting it or reading credentials."""
    if runtime.backend == "native":
        return AgentRuntimeProbe(
            runtime_id=runtime.id,
            available=True,
            enabled=runtime.enabled,
            backend=runtime.backend,
            source="builtin",
        )
    if not runtime.enabled:
        return AgentRuntimeProbe(
            runtime_id=runtime.id,
            available=False,
            enabled=False,
            backend=runtime.backend,
            command=runtime.command,
            error_code="agent_runtime_disabled",
            error="runtime is disabled",
        )
    command = str(runtime.command or "").strip()
    if not command:
        return AgentRuntimeProbe(
            runtime_id=runtime.id,
            available=False,
            enabled=True,
            backend=runtime.backend,
            error_code="agent_runtime_command_missing",
            error="runtime command is missing",
        )

    if is_explicit_absolute(command):
        candidate = Path(command).expanduser()
        if candidate.is_file():
            if os.name != "nt" and not os.access(candidate, os.X_OK):
                return AgentRuntimeProbe(
                    runtime_id=runtime.id,
                    available=False,
                    enabled=True,
                    backend=runtime.backend,
                    command=command,
                    error_code="agent_runtime_not_executable",
                    error=f"configured runtime command is not executable: {command}",
                )
            return AgentRuntimeProbe(
                runtime_id=runtime.id,
                available=True,
                enabled=True,
                backend=runtime.backend,
                command=command,
                resolved_command=_normalize_command_path(candidate),
                source="configured",
            )
        return AgentRuntimeProbe(
            runtime_id=runtime.id,
            available=False,
            enabled=True,
            backend=runtime.backend,
            command=command,
            error_code="agent_runtime_command_not_found",
            error=f"configured runtime command does not exist: {command}",
        )

    if "/" in command or "\\" in command:
        return AgentRuntimeProbe(
            runtime_id=runtime.id,
            available=False,
            enabled=True,
            backend=runtime.backend,
            command=command,
            error_code="agent_runtime_command_unsafe",
            error="runtime command must be a bare executable name or an absolute path",
        )

    search_path = effective_runtime_path(path_env)
    resolved = shutil.which(command, path=search_path)
    if resolved:
        return AgentRuntimeProbe(
            runtime_id=runtime.id,
            available=True,
            enabled=True,
            backend=runtime.backend,
            command=command,
            resolved_command=_normalize_command_path(resolved),
            source="path",
        )
    # Cursor installs historically used either `agent` or `cursor-agent`.
    if runtime.id == "cursor-acp":
        for alias in ("cursor-agent",):
            alias_resolved = shutil.which(alias, path=search_path)
            if alias_resolved:
                return AgentRuntimeProbe(
                    runtime_id=runtime.id,
                    available=True,
                    enabled=True,
                    backend=runtime.backend,
                    command=alias,
                    resolved_command=_normalize_command_path(alias_resolved),
                    source="path-alias",
                )
    return AgentRuntimeProbe(
        runtime_id=runtime.id,
        available=False,
        enabled=True,
        backend=runtime.backend,
        command=command,
        error_code="agent_runtime_not_found",
        error=f"{command} was not found on PATH",
    )


def public_runtime_config(runtime: AgentRuntimeConfig) -> dict[str, Any]:
    """Return runtime metadata safe for the GUI and logs."""
    return {
        "id": runtime.id,
        "name": runtime.name,
        "backend": runtime.backend,
        "enabled": bool(runtime.enabled),
        "command": runtime.command,
        "args": list(runtime.args),
        "env_keys": sorted(runtime.env),
        "has_env": bool(runtime.env),
        "cwd": runtime.cwd,
        "preset": bool(runtime.preset),
        "notes": runtime.notes,
    }


def discover_agent_runtimes(
    value: Any,
    *,
    path_env: str | None = None,
) -> dict[str, Any]:
    """Return a deterministic runtime inventory without launching any CLI."""
    runtimes = runtime_configs(value)
    rows: list[dict[str, Any]] = []
    available: list[str] = []
    missing: list[str] = []
    disabled: list[str] = []
    effective_path = effective_runtime_path(path_env)
    for runtime in runtimes:
        probe = probe_agent_runtime(runtime, path_env=effective_path)
        rows.append({**public_runtime_config(runtime), "probe": probe.to_dict()})
        if not runtime.enabled:
            disabled.append(runtime.id)
        elif probe.available:
            available.append(runtime.id)
        else:
            missing.append(runtime.id)
    return {
        "ok": True,
        "path_env_present": bool(effective_path),
        "available": available,
        "missing": missing,
        "disabled": disabled,
        "runtimes": rows,
    }

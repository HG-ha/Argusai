"""Scoped command execution for the AI assistant.

The assistant never receives arbitrary shell access.  Commands are described as
structured argv lists, checked against a small policy, and executed without a
shell so pipes, redirects, and command chaining are not interpreted.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import platform
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from argusai.core.infra.win_stdio import devnull_stdin_fd, ensure_valid_stdio, quiet_subprocess_kwargs

log = logging.getLogger("argusai.command")


# Tokens that suggest the AI is trying to chain commands. Since we always
# invoke via ``asyncio.create_subprocess_exec`` (no shell), these characters
# in argv are NOT a command-injection vector. We only block the unambiguous
# shell-chain operators as a sanity tripwire and let payload-friendly chars
# (``;``, ``&``, ``>``, ``<``) through so cookies/headers/JSON bodies work.
BLOCKED_TOKENS = {"&&", "||", "`", "$("}
OUTPUT_LIMIT = 12000


@dataclass
class CommandRequest:
    command: str
    args: list[str] = field(default_factory=list)
    target: str = ""
    scope: list[str] = field(default_factory=list)
    risk: str = "medium"
    timeout: float = 30.0


def normalize_scope(scope: str | list[str] | None) -> list[str]:
    if not scope:
        return []
    if isinstance(scope, str):
        return [s.strip().lower() for s in scope.split(",") if s.strip()]
    return [str(s).strip().lower() for s in scope if str(s).strip()]


def host_from_target(target: str) -> str:
    raw = (target or "").strip()
    if not raw:
        return ""
    try:
        return str(ipaddress.ip_address(raw.strip("[]"))).lower()
    except ValueError:
        pass
    parsed = urlparse(raw if "://" in raw else f"//{raw}")
    host = parsed.hostname or raw.split("/")[0].split(":")[0]
    return host.strip("[]").lower()


def in_scope(target: str, scope: list[str]) -> bool:
    host = host_from_target(target)
    if not host:
        return False
    if not scope:
        return True
    for raw_item in scope:
        cleaned = str(raw_item or "").strip().lower()
        if not cleaned:
            continue
        if cleaned == "*":
            return True
        item = host_from_target(cleaned)
        if item == "*":
            return True
        item = item.lstrip("*.").strip()
        if not item:
            continue
        if host == item or host.endswith("." + item):
            return True
        try:
            if ipaddress.ip_address(host) == ipaddress.ip_address(item):
                return True
        except ValueError:
            pass
    return False


def _runtime_path() -> str:
    # Lazy import avoids circular import through agent_runtimes -> tools -> command.
    from argusai.core.agent_runtimes.discovery import effective_runtime_path

    return effective_runtime_path()


def _kill_process_tree(proc: asyncio.subprocess.Process) -> None:
    """Terminate a timed-out subprocess and its descendants."""
    pid = getattr(proc, "pid", None)
    if sys.platform.startswith("win"):
        if isinstance(pid, int) and pid > 0:
            try:
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(pid)],
                    check=False,
                    capture_output=True,
                    timeout=5,
                    **quiet_subprocess_kwargs(),
                )
            except Exception:
                pass
        if proc.returncode is None:
            try:
                proc.kill()
            except (ProcessLookupError, OSError):
                pass
        return
    if isinstance(pid, int) and pid > 0:
        try:
            pgid = os.getpgid(pid)
            if pgid != os.getpgrp():
                os.killpg(pgid, signal.SIGKILL)
                return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    if proc.returncode is None:
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass


def discover_network_tools() -> dict[str, Any]:
    names = ["nmap", "mtr", "traceroute", "tracert", "ping", "nslookup", "dig", "curl", "whois"]
    search_path = _runtime_path()
    found = {name: shutil.which(name, path=search_path) for name in names}
    return {
        "platform": platform.system().lower(),
        "tools": found,
        "preferred_trace": "mtr" if found.get("mtr") else ("traceroute" if found.get("traceroute") else "tracert"),
    }


class CommandRunner:
    """Execute a validated command without invoking a shell."""

    def validate(self, req: CommandRequest) -> dict[str, Any]:
        command_path = shutil.which(req.command, path=_runtime_path())
        if not command_path:
            return {"ok": False, "error": f"tool not found: {req.command}"}
        if not in_scope(req.target, req.scope):
            return {
                "ok": False,
                "error": f"target out of authorized scope: {req.target}",
                "target": req.target,
                "scope": req.scope,
            }
        joined = [req.command, *req.args]
        if any(token in part for part in joined for token in BLOCKED_TOKENS):
            return {"ok": False, "error": "blocked shell metacharacter in command arguments"}
        return {"ok": True, "path": command_path}

    async def run(self, req: CommandRequest) -> dict[str, Any]:
        check = self.validate(req)
        started = time.time()
        if not check.get("ok"):
            return {
                "ok": False,
                "command": req.command,
                "args": req.args,
                "risk": req.risk,
                "target": req.target,
                "error": check.get("error"),
            }

        ensure_valid_stdio()
        from pathlib import Path
        import tempfile

        from argusai.core.infra.shell_proxy_inject import (
            _SHIMMED_COMMANDS,
            apply_shell_proxy_injection,
            resolve_shim_python_executable,
            wrap_argv_with_strict_net_sandbox,
        )

        try:
            from argusai.core.paths import PathManager

            shim_root = PathManager().app_root / "runtime_proxy_inject"
            shim_root.mkdir(parents=True, exist_ok=True)
        except Exception:
            shim_root = Path(tempfile.gettempdir()) / "argusai-proxy-inject"

        py_for_shim = resolve_shim_python_executable(shim_root)
        base_env = dict(os.environ)
        base_env["PATH"] = _runtime_path()
        injected_env, proxy_meta = apply_shell_proxy_injection(
            base_env,
            sandbox_root=shim_root,
            python_executable=py_for_shim,
        )
        exec_argv = [check["path"], *req.args]
        child_env: dict[str, str] | None = base_env
        is_win = platform.system().lower().startswith("win")
        if proxy_meta.get("injected"):
            child_env = injected_env
            shim_dir = proxy_meta.get("shim_dir")
            cmd_lower = str(req.command or "").strip().lower()
            if shim_dir and cmd_lower in _SHIMMED_COMMANDS:
                if is_win:
                    shim_py = Path(shim_dir).parent / "argusai_proxy_shim.py"
                    if py_for_shim and shim_py.is_file():
                        exec_argv = [py_for_shim, str(shim_py), cmd_lower, *req.args]
                else:
                    candidate = Path(shim_dir) / cmd_lower
                    if candidate.is_file():
                        exec_argv = [str(candidate), *req.args]
        spawn_argv = wrap_argv_with_strict_net_sandbox(exec_argv, proxy_meta)

        proc_kwargs = dict(quiet_subprocess_kwargs())
        if not is_win:
            proc_kwargs["start_new_session"] = True
        stdin_fd = devnull_stdin_fd()
        try:
            proc = await asyncio.create_subprocess_exec(
                *spawn_argv,
                env=child_env,
                stdin=stdin_fd if stdin_fd is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **proc_kwargs,
            )
        finally:
            if stdin_fd is not None:
                try:
                    os.close(stdin_fd)
                except OSError:
                    pass
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=req.timeout)
        except asyncio.TimeoutError:
            _kill_process_tree(proc)
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=5.0)
            except asyncio.TimeoutError:
                stdout, stderr = b"", b""
            timed_out = True
        else:
            timed_out = False

        from argusai.core.infra.win_stdio import decode_os_subprocess_bytes

        duration_ms = int((time.time() - started) * 1000)
        out = decode_os_subprocess_bytes(stdout, prefer_utf8=True)
        err = decode_os_subprocess_bytes(stderr, prefer_utf8=True)
        if timed_out:
            log.warning(
                "command.run_timeout command=%s target=%s duration_ms=%d stderr_head=%r",
                req.command,
                req.target,
                duration_ms,
                err[:160],
            )
        elif proc.returncode != 0:
            log.warning(
                "command.run_nonzero command=%s target=%s exit_code=%s duration_ms=%d stderr_head=%r",
                req.command,
                req.target,
                proc.returncode,
                duration_ms,
                err[:160],
            )
        else:
            log.info(
                "command.run_ok command=%s target=%s duration_ms=%d stdout_chars=%d stderr_chars=%d",
                req.command,
                req.target,
                duration_ms,
                len(out),
                len(err),
            )
        return {
            "ok": proc.returncode == 0 and not timed_out,
            "command": req.command,
            "args": req.args,
            "risk": req.risk,
            "target": req.target,
            "exit_code": proc.returncode,
            "duration_ms": duration_ms,
            "stdout_excerpt": out[:OUTPUT_LIMIT],
            "stderr_excerpt": err[:OUTPUT_LIMIT],
            "truncated": len(out) > OUTPUT_LIMIT or len(err) > OUTPUT_LIMIT,
            "timed_out": timed_out,
        }

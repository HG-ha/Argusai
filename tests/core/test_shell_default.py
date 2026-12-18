"""Shell default setting + bash/heredoc routing guards."""

from __future__ import annotations

from unittest import mock

import pytest

from argusai.core.settings import normalize_default_shell
from argusai.core.workspace.session_sandbox import (
    _is_wsl_bash_stub,
    _normalize_bash_newlines,
    _resolve_snippet_shell,
    _script_looks_like_bash,
    _ssh_stdin_risk_hint,
    clear_shell_capability_note_cache,
    shell_capability_note,
)


def test_normalize_default_shell() -> None:
    assert normalize_default_shell("AUTO") == "auto"
    assert normalize_default_shell("PowerShell") == "powershell"
    assert normalize_default_shell("weird") == "auto"


@pytest.mark.parametrize(
    "script",
    [
        "#!/bin/bash\necho hi",
        "cat <<'EOF'\nhello\nEOF",
        "set -euo pipefail\nss -tuln",
        "ufw status",
    ],
)
def test_script_looks_like_bash(script: str) -> None:
    assert _script_looks_like_bash(script)


def test_bash_heredoc_routes_to_bash_when_available() -> None:
    script = "cat <<'EOF'\nx\nEOF"
    with mock.patch(
        "argusai.core.workspace.session_sandbox.find_bash_executable",
        return_value=r"C:\Program Files\Git\bin\bash.exe",
    ):
        shell, note, err = _resolve_snippet_shell("", script, default_shell="powershell")
    assert err is None
    assert shell == "bash"
    assert note and "bash" in note


def test_bash_heredoc_errors_when_bash_missing() -> None:
    script = "#!/usr/bin/env bash\necho hi"
    with mock.patch(
        "argusai.core.workspace.session_sandbox.find_bash_executable",
        return_value=None,
    ):
        shell, note, err = _resolve_snippet_shell("", script, default_shell="cmd")
    assert shell == "cmd"
    assert note is None
    assert err and "Refusing to auto-route" in err
    assert "shell_session_start" in err


def test_default_shell_honored_when_empty_request() -> None:
    with mock.patch("argusai.core.workspace.session_sandbox.platform.system", return_value="Windows"):
        with mock.patch(
            "argusai.core.workspace.session_sandbox.find_bash_executable",
            return_value=None,
        ):
            shell, note, err = _resolve_snippet_shell("", "echo hi", default_shell="cmd")
    assert err is None
    assert shell == "cmd"
    assert note is None


def test_shell_capability_note_mentions_default() -> None:
    clear_shell_capability_note_cache()
    fake = {
        "platform": "Windows",
        "shells": [
            {"name": "powershell", "available": True, "version": "5.1"},
            {"name": "bash", "available": True, "version": "5.0"},
        ],
    }
    with mock.patch(
        "argusai.core.workspace.session_sandbox.discover_shell_environments",
        return_value=fake,
    ):
        clear_shell_capability_note_cache()
        text = shell_capability_note(default_shell="bash")
    assert "Settings default shell" in text
    assert "`bash`" in text


def test_shell_capability_note_treats_git_bash_and_mentions_ssh() -> None:
    clear_shell_capability_note_cache()
    fake = {
        "platform": "Windows",
        "shells": [
            {"name": "powershell", "available": True, "version": "5.1"},
            {"name": "git-bash", "available": True, "version": "5.2"},
        ],
    }
    with mock.patch(
        "argusai.core.workspace.session_sandbox.discover_shell_environments",
        return_value=fake,
    ):
        clear_shell_capability_note_cache()
        text = shell_capability_note(default_shell="auto")
    assert "Git Bash" in text or "available" in text
    assert "ssh -n" in text or "shell_session_start" in text


def test_wsl_bash_stub_detection() -> None:
    assert _is_wsl_bash_stub(r"C:\Windows\System32\bash.exe")
    assert _is_wsl_bash_stub(r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\bash.exe")
    assert not _is_wsl_bash_stub(r"C:\Program Files\Git\bin\bash.exe")


def test_normalize_bash_newlines_strips_crlf() -> None:
    assert _normalize_bash_newlines("cat <<'EOF'\r\nhello\r\nEOF\r\n") == "cat <<'EOF'\nhello\nEOF\n"


def test_ssh_stdin_risk_hint() -> None:
    assert _ssh_stdin_risk_hint("echo hi") is None
    assert _ssh_stdin_risk_hint("ssh -n host 'uptime'") is None
    assert _ssh_stdin_risk_hint("ssh host 'uptime'") is not None
    assert "BatchMode" in (_ssh_stdin_risk_hint("ssh user@host bash -s") or "")


def test_decode_process_bytes_reads_active_os_encoding_with_replace_safety_net(monkeypatch) -> None:
    from argusai.core.infra import win_stdio
    from argusai.core.workspace.session_sandbox import _decode_process_bytes, _decode_process_output

    assert _decode_process_bytes("正常输出".encode("utf-8")) == "正常输出"
    assert _decode_process_bytes("中文错误".encode("utf-16")) == "中文错误"

    # Native child emitted bytes in the active OS code page (tested for both cp936 and cp932, no hardcoded gb18030).
    for active_enc, sample in (
        ("cp936", "无法将“foo”项识别为 cmdlet 的名称。"),
        ("cp932", "用語 'foo' は、コマンドレットの名前として認識されません。"),
    ):
        monkeypatch.setattr(win_stdio, "os_native_encodings", lambda enc=active_enc: (enc,))
        raw_err = sample.encode(active_enc)
        decoded = _decode_process_bytes(raw_err)
        assert decoded == sample and "\ufffd" not in decoded
        combined = _decode_process_output("标准输出\n".encode("utf-8"), raw_err)
        assert combined == f"标准输出\n{sample}"

    # Purely corrupt bytes still survive via the last-resort errors="replace" safety net.
    monkeypatch.setattr(win_stdio, "os_native_encodings", lambda: ("utf-8",))
    corrupt = _decode_process_bytes(b"prefix-\xff\xfe-suffix")
    assert "prefix-" in corrupt and "-suffix" in corrupt and "\ufffd" in corrupt


def test_os_native_encodings_normalizes_cp65001_and_reads_active_cp() -> None:
    from argusai.core.infra.win_stdio import _normalize_codepage_name, os_native_encodings

    assert _normalize_codepage_name("cp65001") == "utf-8"
    assert _normalize_codepage_name("CP936") == "cp936"
    encs = os_native_encodings()
    assert isinstance(encs, tuple) and len(encs) >= 1
    assert all(isinstance(e, str) and e for e in encs)


def test_mixed_utf8_and_native_codepage_lines_and_incremental_log_read(monkeypatch, tmp_path) -> None:
    from argusai.core.infra import win_stdio
    from argusai.core.workspace.shell_sessions import _read_log

    monkeypatch.setattr(win_stdio, "os_native_encodings", lambda: ("cp936",))

    # Merged STDOUT+STDERR log containing UTF-8 PowerShell lines + CP936 native child line.
    mixed = (
        "PowerShell UTF-8 输出第一行\r\n".encode("utf-8")
        + '错误: 没有找到进程 "chrome.exe"。\r\n'.encode("cp936")
        + "__ARGUSAI_CMD_DONE__\r\n".encode("utf-8")
    )
    decoded_mixed = win_stdio.decode_os_subprocess_bytes(mixed, prefer_utf8=True)
    assert "PowerShell UTF-8 输出第一行" in decoded_mixed
    assert '错误: 没有找到进程 "chrome.exe"。' in decoded_mixed
    assert "__ARGUSAI_CMD_DONE__" in decoded_mixed
    assert "\ufffd" not in decoded_mixed

    # Incremental log reading across small max_chars must never split a 3-byte UTF-8 CJK char into \ufffd.
    log_path = tmp_path / "shell.log"
    full_text = "第一行中文输出测试\n第二行重庆数字资产平台\n__ARGUSAI_CMD_DONE__\n"
    log_path.write_bytes(full_text.encode("utf-8"))

    offset = 0
    chunks: list[str] = []
    size = log_path.stat().st_size
    while offset < size:
        piece, next_offset = _read_log(log_path, offset, max_chars=3)
        assert next_offset > offset
        assert "\ufffd" not in piece
        chunks.append(piece)
        offset = next_offset
    assert "".join(chunks) == full_text


def test_browser_attach_taskkill_cp936_decodes_cleanly(monkeypatch) -> None:
    from types import SimpleNamespace
    from argusai.core.browser import browser_attach
    from argusai.core.infra import win_stdio

    monkeypatch.setattr(browser_attach, "_os_key", lambda: "win")
    monkeypatch.setattr(win_stdio, "os_native_encodings", lambda: ("cp936",))
    monkeypatch.setattr(browser_attach.time, "sleep", lambda *_: None)
    cp936_not_found = '错误: 没有找到进程 "chrome.exe"。\r\n'.encode("cp936")
    monkeypatch.setattr(
        browser_attach.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(returncode=128, stdout=b"", stderr=cp936_not_found),
    )
    res = browser_attach.kill_browser_processes("chrome")
    assert res["ok"] is True
    assert res["errors"] == []


def test_find_bash_prefers_explicit_env_and_scans_full_path_past_wsl_stub(monkeypatch, tmp_path) -> None:
    import os
    from argusai.core.workspace import session_sandbox as sb

    # 1. Explicit env var (e.g. ARGUSAI_BASH_PATH / GIT_BASH_PATH) wins first.
    explicit_bash = tmp_path / "custom" / "bash.exe"
    explicit_bash.parent.mkdir(parents=True)
    explicit_bash.write_bytes(b"")
    monkeypatch.setattr(sb.platform, "system", lambda: "Windows")
    monkeypatch.setenv("ARGUSAI_BASH_PATH", str(explicit_bash))
    assert sb.find_bash_executable() == str(explicit_bash)
    monkeypatch.delenv("ARGUSAI_BASH_PATH", raising=False)

    # 2. Full PATH scan finds real bash.exe placed AFTER System32 WSL stub in PATH.
    fake_sys32 = tmp_path / "Windows" / "System32"
    fake_user_bin = tmp_path / "UserTools" / "bin"
    fake_sys32.mkdir(parents=True)
    fake_user_bin.mkdir(parents=True)
    (fake_sys32 / "bash.exe").write_bytes(b"")
    real_bash = fake_user_bin / "bash.exe"
    real_bash.write_bytes(b"")
    for var in ("ARGUSAI_BASH_PATH", "GIT_BASH_PATH", "CLAUDE_CODE_GIT_BASH_PATH", "SHELL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PATH", f"{fake_sys32}{os.pathsep}{fake_user_bin}")
    assert sb.find_bash_executable() == str(real_bash)


def test_find_bash_discovers_git_on_custom_drive_and_uses_posix_script_path(monkeypatch, tmp_path) -> None:
    from argusai.core.workspace import session_sandbox as sb

    fake_git_root = tmp_path / "CustomDrive" / "Git"
    (fake_git_root / "cmd").mkdir(parents=True)
    (fake_git_root / "bin").mkdir(parents=True)
    fake_git = fake_git_root / "cmd" / "git.exe"
    fake_bash = fake_git_root / "bin" / "bash.exe"
    fake_git.write_bytes(b"")
    fake_bash.write_bytes(b"")

    monkeypatch.setattr(sb.platform, "system", lambda: "Windows")
    for var in ("ARGUSAI_BASH_PATH", "GIT_BASH_PATH", "CLAUDE_CODE_GIT_BASH_PATH", "SHELL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("PATH", str(fake_git_root / "cmd"))
    monkeypatch.setattr(sb.shutil, "which", lambda name: str(fake_git) if name == "git" else r"C:\Windows\System32\bash.exe")

    found = sb.find_bash_executable()
    assert found == str(fake_bash)

    script_p = tmp_path / "sub" / "snippet.sh"
    argv = sb._shell_argv("bash", script_p)
    assert argv[0] == str(fake_bash)
    assert "\\" not in argv[1]
    assert argv[1].endswith("/sub/snippet.sh")


def test_explicit_bash_request_never_falls_back_to_wsl_stub(monkeypatch) -> None:
    from argusai.core.workspace import session_sandbox as sb

    monkeypatch.setattr(sb.platform, "system", lambda: "Windows")
    monkeypatch.setattr(sb, "find_bash_executable", lambda: None)

    shell, note, err = sb._resolve_snippet_shell("bash", "echo hi")
    assert shell == "bash"
    assert note is None
    assert err and "WSL System32 stub" in err


def test_real_git_bash_snippet_runs_on_windows_host(tmp_path) -> None:
    import asyncio
    import sys
    from argusai.core.workspace import session_sandbox as sb

    if not sys.platform.startswith("win") or not sb.find_bash_executable():
        return
    root = tmp_path / "sandbox"
    root.mkdir()
    res = asyncio.run(
        sb.run_shell_snippet(
            root,
            "echo '中文输出' && cat <<'EOF'\nheredoc_ok\nEOF\n",
            shell="bash",
        )
    )
    assert res["ok"] is True, res
    assert res["exit_code"] == 0
    assert "中文输出" in res["stdout_excerpt"]
    assert "heredoc_ok" in res["stdout_excerpt"]


def test_powershell_snippet_utf8_parse_error_and_exit_code(tmp_path) -> None:
    import asyncio
    import sys

    if not sys.platform.startswith("win"):
        return
    from argusai.core.workspace.session_sandbox import run_shell_snippet

    root = tmp_path / "sandbox"
    root.mkdir()

    bad = asyncio.run(run_shell_snippet(root, "$x = (\n", shell="powershell"))
    assert bad["ok"] is False
    assert bad["exit_code"] != 0
    assert "\ufffd" not in (bad.get("stderr_excerpt") or "")
    assert "ParserError" in (bad.get("stderr_excerpt") or "") or "ExpectedExpression" in (bad.get("stderr_excerpt") or "")

    rc42 = asyncio.run(run_shell_snippet(root, "Write-Output '中文测试'; exit 42\n", shell="powershell"))
    assert rc42["ok"] is False
    assert rc42["exit_code"] == 42
    assert "中文测试" in (rc42.get("stdout_excerpt") or "")

    handled = asyncio.run(run_shell_snippet(
        root,
        "cmd /c exit 7\nif ($LASTEXITCODE -ne 0) { Write-Output 'handled-ok' }\n",
        shell="powershell",
    ))
    assert handled["ok"] is True
    assert handled["exit_code"] == 0
    assert "handled-ok" in (handled.get("stdout_excerpt") or "")

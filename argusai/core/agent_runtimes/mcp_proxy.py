"""Minimal stdio MCP server forwarding calls to the loopback tool broker."""

from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from typing import Any, Callable

MCP_PROTOCOL_VERSION = "2024-11-05"
_LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _broker_post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    base = str(os.environ.get("ARGUSAI_TOOL_BROKER_URL") or "").rstrip("/")
    token = str(os.environ.get("ARGUSAI_TOOL_BROKER_TOKEN") or "")
    if not base or not token:
        raise RuntimeError("ArgusAI tool broker environment is missing")
    request = urllib.request.Request(
        f"{base}{path}",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with _LOOPBACK_OPENER.open(request, timeout=660) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8"))
        except Exception:
            detail = {"error": str(exc)}
        raise RuntimeError(str(detail.get("error") or exc)) from exc


def _handle(method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "initialize":
        return {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "argusai-tools", "version": "1"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        result = _broker_post("/v1/tools/list", {})
        if not result.get("ok"):
            raise RuntimeError(str(result.get("error") or "tool listing failed"))
        return {"tools": list(result.get("tools") or [])}
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments")
        meta = params.get("_meta")
        call_id = str(meta.get("progressToken") or "") if isinstance(meta, dict) else ""
        result = _broker_post("/v1/tools/call", {
            "name": name,
            "arguments": arguments if isinstance(arguments, dict) else {},
            "call_id": call_id,
        })
        payload = result.get("result") if result.get("ok") else result
        text = json.dumps(payload, ensure_ascii=False, default=str)
        return {
            "content": [{"type": "text", "text": text}],
            "structuredContent": payload if isinstance(payload, dict) else {"value": payload},
            "isError": not bool(result.get("ok")),
        }
    raise KeyError(method)


def _handle_raw_line(raw_line: bytes) -> dict[str, Any] | None:
    if not raw_line.strip():
        return None
    try:
        message = json.loads(raw_line.decode("utf-8"))
    except Exception:
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32700, "message": "Parse error"},
        }
    if not isinstance(message, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }
    request_id = message.get("id")
    raw_method = message.get("method")
    if request_id is None:
        return None
    if not isinstance(raw_method, str) or not raw_method:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32600, "message": "Invalid Request"},
        }
    method = raw_method
    try:
        params = message.get("params")
        result = _handle(method, params if isinstance(params, dict) else {})
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    except KeyError:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    except Exception as exc:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32000, "message": str(exc)},
        }


def _write_response(response: dict[str, Any]) -> bool:
    try:
        sys.stdout.buffer.write(
            json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\n"
        )
        sys.stdout.buffer.flush()
        return True
    except (BrokenPipeError, OSError):
        return False


def _watch_parent_posix(
    initial_ppid: int,
    stop_event: threading.Event,
    *,
    poll_interval: float = 1.0,
    on_parent_exit: Callable[[], None] | None = None,
) -> None:
    exit_fn = on_parent_exit or (lambda: os._exit(0))
    while not stop_event.wait(max(0.05, float(poll_interval))):
        if os.getppid() != initial_ppid:
            exit_fn()
            return


def _watch_parent_windows(
    initial_ppid: int,
    stop_event: threading.Event,
    *,
    poll_interval_ms: int = 1000,
    on_parent_exit: Callable[[], None] | None = None,
) -> None:
    exit_fn = on_parent_exit or (lambda: os._exit(0))
    try:
        import ctypes
        from ctypes import wintypes

        SYNCHRONIZE = 0x00100000
        WAIT_OBJECT_0 = 0x00000000
        WAIT_TIMEOUT = 0x00000102
        ERROR_INVALID_PARAMETER = 87

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        open_process.restype = wintypes.HANDLE
        wait_for_single_object = kernel32.WaitForSingleObject
        wait_for_single_object.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        wait_for_single_object.restype = wintypes.DWORD
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL

        handle = open_process(SYNCHRONIZE, False, int(initial_ppid))
        if not handle:
            if ctypes.get_last_error() == ERROR_INVALID_PARAMETER:
                exit_fn()
            return
        try:
            while not stop_event.is_set():
                status = wait_for_single_object(handle, max(50, int(poll_interval_ms)))
                if status == WAIT_OBJECT_0:
                    exit_fn()
                    return
                if status != WAIT_TIMEOUT:
                    return
        finally:
            close_handle(handle)
    except Exception:
        return


def _start_parent_watchdog(stop_event: threading.Event) -> threading.Thread | None:
    initial_ppid = os.getppid()
    if initial_ppid <= 1:
        return None
    target = _watch_parent_windows if sys.platform.startswith("win") else _watch_parent_posix
    thread = threading.Thread(
        target=target,
        args=(initial_ppid, stop_event),
        name="argusai-mcp-proxy-watchdog",
        daemon=True,
    )
    thread.start()
    return thread


def main() -> None:
    stop_event = threading.Event()
    _start_parent_watchdog(stop_event)
    try:
        for raw_line in sys.stdin.buffer:
            response = _handle_raw_line(raw_line)
            if response is None:
                continue
            if not _write_response(response):
                return
    finally:
        stop_event.set()


if __name__ == "__main__":
    main()

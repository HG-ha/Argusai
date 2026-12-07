"""Unit and integration tests for dual-plane outbound proxy, MITM anti-loop,
local dual-protocol relay, settings persistence, and transparent shell injection.
"""

from __future__ import annotations

import asyncio
import json
import os
import struct
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from argusai.core.ai import AIEndpoint
from argusai.core.infra import outbound_proxy as op
from argusai.core.infra.shell_proxy_inject import (
    PROXY_INJECT_DIRNAME,
    apply_shell_proxy_injection,
    wrap_argv_with_strict_net_sandbox,
)
from argusai.core.settings import AppSettings, SettingsManager, _parse


@pytest.fixture(autouse=True)
def _reset_proxy_runtime():
    """Keep global runtime proxy state isolated across tests."""
    op.configure_runtime_proxies(op.OutboundProxyConfig(), op.AIProxyConfig(), ai_endpoint_hosts=())
    op.clear_active_mitm_proxy()
    yield
    op.configure_runtime_proxies(op.OutboundProxyConfig(), op.AIProxyConfig(), ai_endpoint_hosts=())
    op.clear_active_mitm_proxy()


def test_build_proxy_url_schemes_credentials_and_dns():
    # socks5 upgraded to socks5h when proxy_dns=True
    assert op.build_proxy_url("socks5://127.0.0.1:1080", proxy_dns=True) == "socks5h://127.0.0.1:1080"
    assert op.build_proxy_url("socks5://127.0.0.1:1080", proxy_dns=False) == "socks5://127.0.0.1:1080"
    assert op.build_proxy_url("socks5h://proxy.local:1080", "alice", "p@ss:1") == (
        "socks5h://alice:p%40ss%3A1@proxy.local:1080"
    )
    assert op.build_proxy_url("http://proxy.local:8080") == "http://proxy.local:8080"
    assert op.build_proxy_url("https://proxy.local:8443") == "https://proxy.local:8443"
    # Vendor colon-quad format: [scheme://]host:port:user:pass (including ':' inside password)
    assert op.build_proxy_url("proxy.example:6666:user-1:p:ss@1") == (
        "http://user-1:p%3Ass%401@proxy.example:6666"
    )
    assert op.build_proxy_url("socks5://proxy.example:6666:user-1:secret", proxy_dns=True) == (
        "socks5h://user-1:secret@proxy.example:6666"
    )
    assert op.redact_proxy_url("proxy.example:6666:user-1:secret") == (
        "http://user-1:***@proxy.example:6666"
    )

    with pytest.raises(ValueError):
        op.build_proxy_url("ftp://proxy.local:21")
    with pytest.raises(ValueError):
        op.build_proxy_url("http://")


def test_redact_proxy_url_masks_password_only():
    assert op.redact_proxy_url("socks5h://alice:secret123@proxy.example:1080") == (
        "socks5h://alice:***@proxy.example:1080"
    )
    assert op.redact_proxy_url("http://127.0.0.1:7890") == "http://127.0.0.1:7890"


def test_host_matches_bypass_wildcards_cidr_and_loopback():
    bypass = ("127.0.0.1", "localhost", "::1", "*.internal.corp", ".corp.local", "10.0.0.0/8")
    assert op.host_matches_bypass("127.0.0.1", bypass)
    assert op.host_matches_bypass("localhost", bypass)
    assert op.host_matches_bypass("::1", bypass)
    assert op.host_matches_bypass("api.internal.corp", bypass)
    assert op.host_matches_bypass("internal.corp", bypass)
    assert op.host_matches_bypass("db.corp.local", bypass)
    assert op.host_matches_bypass("10.24.0.5", bypass)
    assert not op.host_matches_bypass("example.com", bypass)
    assert not op.host_matches_bypass("192.168.1.10", bypass)
    assert op.url_matches_bypass("http://127.0.0.1:11434/v1/chat/completions", bypass)
    assert not op.url_matches_bypass("https://api.openai.com/v1/chat/completions", bypass)


def test_mitm_anti_loop_falls_back_to_pre_snapshot():
    from argusai.core.security.system_proxy import SystemProxySnapshot

    # Windows / flat server snapshot
    pre_snap = SystemProxySnapshot(enabled=True, server="127.0.0.1:7890", platform="win32")
    op.register_active_mitm_proxy("127.0.0.1", 8866, pre_snapshot=pre_snap)

    # OS system proxy currently points at ArgusAI's own MITM port 8866!
    with patch.dict(os.environ, {}, clear=True), patch(
        "urllib.request.getproxies",
        return_value={"http": "http://127.0.0.1:8866", "https": "http://127.0.0.1:8866"},
    ):
        resolved = op.resolve_system_proxy_url(proxy_dns=True)
    assert resolved == "http://127.0.0.1:7890"

    # macOS per-service snapshot
    mac_snap = SystemProxySnapshot(
        enabled=False,
        platform="darwin",
        macos_restore=[{"service": "Wi-Fi", "https": {"enabled": True, "server": "127.0.0.1", "port": 7897}}],
    )
    op.register_active_mitm_proxy("127.0.0.1", 8866, pre_snapshot=mac_snap)
    with patch.dict(os.environ, {}, clear=True), patch(
        "urllib.request.getproxies",
        return_value={"http": "http://127.0.0.1:8866"},
    ):
        resolved_mac = op.resolve_system_proxy_url(proxy_dns=True)
    assert resolved_mac == "http://127.0.0.1:7897"

    # If there was NO pre-existing proxy before MITM took over, must fall back to direct (""), NEVER loop to 8866!
    op.register_active_mitm_proxy("127.0.0.1", 8866, pre_snapshot=SystemProxySnapshot(enabled=False))
    with patch.dict(os.environ, {}, clear=True), patch(
        "urllib.request.getproxies",
        return_value={"http": "http://127.0.0.1:8866"},
    ):
        resolved = op.resolve_system_proxy_url(proxy_dns=True)
    assert resolved == ""


def test_dual_plane_isolation_target_vs_ai_and_endpoint_overrides():
    target_cfg = op.OutboundProxyConfig(mode="custom", url="socks5://10.20.30.40:1080", proxy_dns=True)
    ai_cfg = op.AIProxyConfig(mode="system")
    op.configure_runtime_proxies(target_cfg, ai_cfg, ai_endpoint_hosts=("api.openai.com",))

    # Target traffic resolves to custom socks5h
    target_up, _ = op.resolve_target_upstream_url()
    assert target_up == "socks5h://10.20.30.40:1080"

    # Per-scan direct override bypasses target outbound proxy
    direct_up, _ = op.resolve_target_upstream_url(override_proxy="direct")
    assert direct_up == ""

    # AI endpoint inherits AI proxy ("system"), NOT target outbound proxy
    ep_inherit = AIEndpoint(name="openai", base_url="https://api.openai.com/v1", model="gpt-4o", proxy_mode="inherit")
    with patch("urllib.request.getproxies", return_value={"https": "http://127.0.0.1:7890"}):
        ai_up, _ = op.resolve_ai_upstream_url(endpoint=ep_inherit)
    assert ai_up == "http://127.0.0.1:7890"

    # Per-endpoint direct override
    ep_direct = AIEndpoint(name="direct", base_url="https://api.deepseek.com/v1", model="deepseek-chat", proxy_mode="direct")
    ai_up_direct, _ = op.resolve_ai_upstream_url(endpoint=ep_direct)
    assert ai_up_direct == ""

    # Per-endpoint custom override
    ep_custom = AIEndpoint(
        name="custom",
        base_url="https://api.anthropic.com",
        model="claude-sonnet-4",
        proxy_mode="custom",
        proxy_url="socks5://127.0.0.1:9050",
    )
    ai_up_custom, _ = op.resolve_ai_upstream_url(endpoint=ep_custom)
    assert ai_up_custom == "socks5h://127.0.0.1:9050"

    # Local Ollama endpoint is auto-bypassed even under system AI proxy
    ep_local = AIEndpoint(name="ollama", base_url="http://127.0.0.1:11434/v1", model="qwen2.5", proxy_mode="inherit")
    with patch("urllib.request.getproxies", return_value={"http": "http://127.0.0.1:7890"}):
        assert op.get_ai_proxy_http_url(endpoint=ep_local) is None

    # Shell bypass automatically includes AI endpoint hosts so shells don't misroute AI calls
    shell_bypass = op.get_shell_bypass_list()
    assert "api.openai.com" in shell_bypass
    assert "127.0.0.1" in shell_bypass


def test_settings_round_trip_outbound_and_ai_proxy(tmp_path: Path):
    settings_path = tmp_path / "settings.json"
    mgr = SettingsManager(path=settings_path)
    s = mgr.get()
    assert s.outbound_proxy.mode == "direct"
    assert s.ai_proxy.mode == "system"

    s.outbound_proxy = op.OutboundProxyConfig(
        mode="custom",
        url="socks5h://proxy.lab:1080",
        username="ops",
        password="secret",
        bypass=["127.0.0.1", "localhost", "::1", "*.lab"],
        proxy_dns=True,
        apply_to_shell=True,
        strict_sandbox_net=True,
    )
    s.ai_proxy = op.AIProxyConfig(mode="custom", url="http://127.0.0.1:7890")
    s.ai_endpoints = [
        AIEndpoint(
            name="ep1",
            base_url="https://api.example.com/v1",
            api_key="sk-test",
            model="test-model",
            proxy_mode="direct",
            proxy_url="",
        )
    ]
    mgr.save(s)

    reloaded = _parse(json.loads(settings_path.read_text(encoding="utf-8")))
    assert reloaded.outbound_proxy.mode == "custom"
    assert reloaded.outbound_proxy.url == "socks5h://proxy.lab:1080"
    assert reloaded.outbound_proxy.username == "ops"
    assert reloaded.outbound_proxy.password == "secret"
    assert "*.lab" in reloaded.outbound_proxy.bypass
    assert reloaded.outbound_proxy.strict_sandbox_net is True
    assert reloaded.ai_proxy.mode == "custom"
    assert reloaded.ai_proxy.url == "http://127.0.0.1:7890"
    assert reloaded.ai_endpoints[0].proxy_mode == "direct"


def test_shell_proxy_injection_is_child_only_and_creates_bundle(tmp_path: Path):
    cfg = op.OutboundProxyConfig(
        mode="custom",
        url="socks5h://user:secret@proxy.example:1080",
        apply_to_shell=True,
        proxy_dns=True,
        strict_sandbox_net=True,
    )
    fake_relay = SimpleNamespace(
        host="127.0.0.1",
        port=45678,
        http_url="http://127.0.0.1:45678",
        socks5h_url="socks5h://127.0.0.1:45678",
    )
    orig_http_proxy = os.environ.get("HTTP_PROXY")
    with patch("argusai.core.infra.shell_proxy_inject.get_target_proxy_relay", return_value=fake_relay):
        child_env, meta = apply_shell_proxy_injection(
            {"PATH": "/usr/bin:/bin"},
            sandbox_root=tmp_path,
            python_executable="/usr/bin/python3",
            cfg=cfg,
        )

    # Main process environment must NEVER be mutated
    assert os.environ.get("HTTP_PROXY") == orig_http_proxy
    assert meta["injected"] is True
    assert meta["relay_port"] == 45678

    # Child env uses local loopback relay (no upstream credentials leaked!)
    assert child_env["HTTP_PROXY"] == "http://127.0.0.1:45678"
    assert child_env["HTTPS_PROXY"] == "http://127.0.0.1:45678"
    assert child_env["ALL_PROXY"] == "socks5h://127.0.0.1:45678"
    assert "secret" not in json.dumps(child_env)
    assert child_env["ARGUSAI_OUTBOUND_PROXY_HOST"] == "127.0.0.1"
    assert child_env["ARGUSAI_OUTBOUND_PROXY_PORT"] == "45678"
    assert "-DsocksProxyPort=45678" in child_env["JAVA_TOOL_OPTIONS"]
    assert "node_proxy_hook.cjs" in child_env["NODE_OPTIONS"]
    assert child_env["PATH"].startswith(str(tmp_path / PROXY_INJECT_DIRNAME / "bin"))

    # Bundle files materialized on disk
    inject_dir = tmp_path / PROXY_INJECT_DIRNAME
    assert (inject_dir / "node_proxy_hook.cjs").is_file()
    assert (inject_dir / "argusai_proxy_shim.py").is_file()
    assert (inject_dir / "curl_home" / ".curlrc").is_file()
    assert (inject_dir / "bin" / "curl").is_file() or (inject_dir / "bin" / "curl.cmd").is_file()

    # Strict sandbox wrapping on macOS
    with patch("platform.system", return_value="Darwin"), patch("shutil.which", return_value="/usr/bin/sandbox-exec"):
        wrapped = wrap_argv_with_strict_net_sandbox(["/bin/bash", "script.sh"], meta)
    assert wrapped[0] == "/usr/bin/sandbox-exec"
    assert wrapped[1] == "-p"
    assert "(deny network-outbound)" in wrapped[2]
    assert "localhost:45678" in wrapped[2]
    assert wrapped[3:] == ["/bin/bash", "script.sh"]


def test_shell_proxy_injection_noop_when_direct_or_disabled(tmp_path: Path):
    base_env = {"PATH": "/usr/bin"}
    child_env, meta = apply_shell_proxy_injection(base_env, sandbox_root=tmp_path)
    assert meta["injected"] is False
    assert "HTTP_PROXY" not in child_env

    cfg_off = op.OutboundProxyConfig(mode="custom", url="http://127.0.0.1:8080", apply_to_shell=False)
    child_env2, meta2 = apply_shell_proxy_injection(base_env, sandbox_root=tmp_path, cfg=cfg_off)
    assert meta2["injected"] is False
    assert "HTTP_PROXY" not in child_env2


def test_local_relay_protocol_handlers_with_in_memory_streams():
    """Verify SOCKS5h + HTTP CONNECT + plain HTTP Connection: close framing without real network sockets."""
    asyncio.run(_exercise_local_relay_protocol_handlers())


async def _exercise_local_relay_protocol_handlers():
    relay = op.LocalProxyRelay("socks5h://proxy.example:1080", ("127.0.0.1", "localhost"))

    class _MemWriter:
        def __init__(self):
            self.buf = bytearray()
            self.closed = False

        def write(self, data: bytes) -> None:
            self.buf.extend(data)

        async def drain(self) -> None:
            return None

        def close(self) -> None:
            self.closed = True

        async def wait_closed(self) -> None:
            return None

        def can_write_eof(self) -> bool:
            return False

    # 1) Test SOCKS5h CONNECT handler (domain ATYP=0x03)
    client_r = asyncio.StreamReader()
    # greeting: VER=5, NMETHODS=1, NOAUTH=0; req: VER=5, CMD=1, RSV=0, ATYP=3, len=11, example.com, port=443
    client_r.feed_data(b"\x01\x00" + b"\x05\x01\x00\x03\x0bexample.com" + struct.pack("!H", 443))
    client_r.feed_eof()
    client_w = _MemWriter()

    up_r = asyncio.StreamReader()
    up_r.feed_data(b"UPSTREAM_OK")
    up_r.feed_eof()
    up_w = _MemWriter()

    captured_targets: list[tuple[str, int]] = []

    async def _fake_connect(host: str, port: int):
        captured_targets.append((host, port))
        return up_r, up_w

    with patch.object(relay, "_connect_target", side_effect=_fake_connect):
        await relay._handle_socks5(client_r, client_w)

    assert captured_targets == [("example.com", 443)]
    assert bytes(client_w.buf).startswith(b"\x05\x00\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00UPSTREAM_OK")

    # 2) Test HTTP CONNECT handler
    client_r2 = asyncio.StreamReader()
    client_r2.feed_data(b"ONNECT target.example:8443 HTTP/1.1\r\nHost: target.example:8443\r\n\r\nPING")
    client_r2.feed_eof()
    client_w2 = _MemWriter()
    up_r2 = asyncio.StreamReader()
    up_r2.feed_data(b"PONG")
    up_r2.feed_eof()
    up_w2 = _MemWriter()
    captured_targets.clear()

    async def _fake_connect2(host: str, port: int):
        captured_targets.append((host, port))
        return up_r2, up_w2

    with patch.object(relay, "_connect_target", side_effect=_fake_connect2):
        await relay._handle_http(b"C", client_r2, client_w2)

    assert captured_targets == [("target.example", 8443)]
    assert bytes(client_w2.buf).startswith(b"HTTP/1.1 200 Connection Established\r\n\r\nPONG")
    assert bytes(up_w2.buf) == b"PING"

    # 3) Test plain HTTP request forces Connection: close to prevent keep-alive pool misrouting
    client_r3 = asyncio.StreamReader()
    client_r3.feed_data(b"ET http://example.org/hello?a=1 HTTP/1.1\r\nHost: example.org\r\nProxy-Connection: keep-alive\r\n\r\n")
    client_r3.feed_eof()
    client_w3 = _MemWriter()
    up_r3 = asyncio.StreamReader()
    up_r3.feed_data(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK")
    up_r3.feed_eof()
    up_w3 = _MemWriter()
    captured_targets.clear()

    async def _fake_connect3(host: str, port: int):
        captured_targets.append((host, port))
        return up_r3, up_w3

    with patch.object(relay, "_connect_target", side_effect=_fake_connect3):
        await relay._handle_http(b"G", client_r3, client_w3)

    assert captured_targets == [("example.org", 80)]
    forwarded = bytes(up_w3.buf).decode("latin-1")
    assert forwarded.startswith("GET /hello?a=1 HTTP/1.1\r\n")
    assert "Connection: close\r\n" in forwarded
    assert "Proxy-Connection" not in forwarded


def test_gui_settings_and_api_contract_roundtrip(tmp_path: Path):
    """Ensure GUI SettingsMixin exposes outbound proxy methods matching api.js."""
    from argusai.gui.settings import SettingsMixin

    class _DummyApi(SettingsMixin):
        def __init__(self, mgr):
            self.settings_mgr = mgr

    api = _DummyApi(SettingsManager(path=tmp_path / "settings.json"))
    initial = api.get_settings()
    assert initial["outbound_proxy"]["mode"] == "direct"
    assert initial["ai_proxy"]["mode"] == "system"
    assert initial["outbound_proxy_status"]["active"] is False

    res = api.save_settings(
        {
            "outbound_proxy": {
                "mode": "custom",
                "url": "socks5h://10.0.0.2:1080",
                "proxy_dns": True,
                "apply_to_shell": True,
            },
            "ai_proxy": {"mode": "direct"},
        }
    )
    assert res["ok"] is True
    assert res["outbound_proxy_status"]["active"] is True
    assert res["outbound_proxy_status"]["proxy_redacted"] == "socks5h://10.0.0.2:1080"

    status = api.get_outbound_proxy_status()
    assert status["ok"] is True
    assert status["active"] is True

    # Confirm api.js wires matching bridge names
    api_js = Path("argusai/webui/src/api.js").read_text(encoding="utf-8")
    assert 'call("test_outbound_proxy"' in api_js
    assert 'call("get_outbound_proxy_status")' in api_js


def test_embedded_injection_scripts_compile_cleanly(tmp_path: Path):
    """Ensure Python sitecustomize snippet, CLI shim helper, and Node CJS preload are syntactically valid."""
    from argusai.core.infra.shell_proxy_inject import (
        NODE_PROXY_PRELOAD_CJS,
        PYTHON_PROXY_SITECUSTOMIZE_SNIPPET,
        SHIM_HELPER_PY,
    )

    compile(PYTHON_PROXY_SITECUSTOMIZE_SNIPPET, "sitecustomize_proxy.py", "exec")
    compile(SHIM_HELPER_PY, "argusai_proxy_shim.py", "exec")
    assert "http.Agent" in NODE_PROXY_PRELOAD_CJS
    assert "https.Agent" in NODE_PROXY_PRELOAD_CJS


def test_end_to_end_relay_socks5h_auth_httpx_socket_and_subprocess(tmp_path: Path):
    """Full loopback integration test:
    target_async_client + create_proxied_socket + injected Python subprocess
    -> LocalProxyRelay (HTTP + SOCKS5h)
    -> authenticated SOCKS5h upstream (verifying remote DNS ATYP=0x03 for 'target.test')
    -> local HTTP origin server.
    """
    asyncio.run(_exercise_e2e_loopback(tmp_path))


async def _exercise_e2e_loopback(tmp_path: Path):
    import subprocess
    import sys

    from argusai.core.infra.httpx_client import target_async_client
    from argusai.core.workspace.session_sandbox import _with_python_sitecustomize

    # 1. Local HTTP origin server
    async def _origin_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
            req_line = head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
            body = json.dumps({"ok": True, "req": req_line}).encode("utf-8")
            resp = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"Connection: close\r\n\r\n"
                + body
            )
            writer.write(resp)
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    origin_srv = await asyncio.start_server(_origin_handler, "127.0.0.1", 0)
    origin_port = origin_srv.sockets[0].getsockname()[1]

    # 2. Local authenticated SOCKS5h upstream server recording remote domain resolutions
    seen_upstream_domains: list[tuple[str, int]] = []
    seen_auth: list[tuple[str, str]] = []

    async def _upstream_socks5_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            ver, nmethods = await reader.readexactly(2)
            assert ver == 5
            methods = await reader.readexactly(nmethods)
            assert 2 in methods  # username/password RFC 1929 offered
            writer.write(b"\x05\x02")
            await writer.drain()

            aver = (await reader.readexactly(1))[0]
            assert aver == 1
            ulen = (await reader.readexactly(1))[0]
            uname = (await reader.readexactly(ulen)).decode("utf-8")
            plen = (await reader.readexactly(1))[0]
            pwd = (await reader.readexactly(plen)).decode("utf-8")
            seen_auth.append((uname, pwd))
            if uname != "ops" or pwd != "s3cret":
                writer.write(b"\x01\x01")
                await writer.drain()
                return
            writer.write(b"\x01\x00")
            await writer.drain()

            req_hdr = await reader.readexactly(4)
            assert req_hdr[0] == 5 and req_hdr[1] == 1 and req_hdr[3] == 3  # CONNECT + DOMAIN
            dlen = (await reader.readexactly(1))[0]
            domain = (await reader.readexactly(dlen)).decode("utf-8")
            dport = struct.unpack("!H", await reader.readexactly(2))[0]
            seen_upstream_domains.append((domain, dport))

            # Resolve 'target.test' on the upstream proxy side to our local origin
            dest_r, dest_w = await asyncio.open_connection("127.0.0.1", origin_port)
            writer.write(b"\x05\x00\x00\x01\x7f\x00\x00\x01" + struct.pack("!H", origin_port))
            await writer.drain()

            async def _copy(src: asyncio.StreamReader, dst: asyncio.StreamWriter):
                try:
                    while True:
                        chunk = await src.read(4096)
                        if not chunk:
                            break
                        dst.write(chunk)
                        await dst.drain()
                except Exception:
                    pass
                finally:
                    try:
                        dst.close()
                    except Exception:
                        pass

            await asyncio.gather(_copy(reader, dest_w), _copy(dest_r, writer))
        finally:
            try:
                writer.close()
            except Exception:
                pass

    upstream_srv = await asyncio.start_server(_upstream_socks5_handler, "127.0.0.1", 0)
    upstream_port = upstream_srv.sockets[0].getsockname()[1]

    try:
        cfg = op.OutboundProxyConfig(
            mode="custom",
            url=f"socks5://127.0.0.1:{upstream_port}",
            username="ops",
            password="s3cret",
            proxy_dns=True,
            apply_to_shell=True,
        )
        op.configure_runtime_proxies(cfg, op.AIProxyConfig(mode="direct"))

        # A) httpx via target_async_client -> relay HTTP -> upstream SOCKS5h -> origin
        async with target_async_client(timeout=5.0) as client:
            r = await client.get(f"http://target.test:{origin_port}/from-httpx")
        assert r.status_code == 200
        assert r.json()["req"].startswith("GET /from-httpx HTTP/1.1")

        # B) blocking socket via create_proxied_socket -> relay SOCKS5h -> upstream SOCKS5h -> origin
        def _sync_probe() -> bytes:
            s = op.create_proxied_socket("target.test", origin_port, timeout=5.0)
            try:
                s.sendall(b"GET /from-sock HTTP/1.1\r\nHost: target.test\r\nConnection: close\r\n\r\n")
                out = bytearray()
                while True:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    out.extend(chunk)
                return bytes(out)
            finally:
                s.close()

        raw_resp = await asyncio.to_thread(_sync_probe)
        assert b"/from-sock" in raw_resp

        # C) Transparently injected Python child subprocess using plain stdlib socket + non-existent domain!
        child_env, meta = apply_shell_proxy_injection(
            dict(os.environ),
            sandbox_root=tmp_path,
            python_executable=sys.executable,
            cfg=cfg,
        )
        assert meta["injected"] is True
        child_env = _with_python_sitecustomize(tmp_path, child_env)
        child_code = (
            "import socket; "
            f"s = socket.create_connection(('target.test', {origin_port}), timeout=5); "
            "s.sendall(b'GET /from-subproc HTTP/1.1\\r\\nHost: target.test\\r\\nConnection: close\\r\\n\\r\\n'); "
            "print(s.recv(4096).decode('utf-8', 'replace')); s.close()"
        )
        proc = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", child_code],
            env=child_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert proc.returncode == 0, f"stderr={proc.stderr}"
        assert "/from-subproc" in proc.stdout

        # Every single one of the 3 clients authenticated with RFC 1929 and resolved 'target.test' remotely!
        assert len(seen_upstream_domains) == 3
        assert all(d == ("target.test", origin_port) for d in seen_upstream_domains)
        assert seen_auth == [("ops", "s3cret")] * 3
    finally:
        upstream_srv.close()
        origin_srv.close()
        await upstream_srv.wait_closed()
        await origin_srv.wait_closed()



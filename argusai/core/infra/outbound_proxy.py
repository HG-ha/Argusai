"""Unified outbound proxy policy, MITM-safe system proxy resolution, and local dual-protocol relay.

Two independent proxy planes are supported:

1. **Target Outbound Proxy** (``OutboundProxyConfig``): routes all target-facing
   audit traffic (scans, Playwright browsers, passive MITM upstream forwarding,
   Agent security tools, raw TCP probes, and injected sandbox shells) through an
   authorized jumpbox / anonymizing proxy to prevent source IP disclosure.
2. **AI Proxy** (``AIProxyConfig`` + optional per-endpoint override): routes LLM
   API traffic independently (defaulting to ``system`` proxy) while automatically
   avoiding loops back into ArgusAI's own local MITM capture proxy.

To avoid external ``socksio`` / ``pysocks`` dependencies and work cleanly with
Chromium (which rejects credentials on ``socks5://`` flags) and CLI tools, any
active upstream proxy (``http://``, ``https://``, ``socks5://``, ``socks5h://``)
is fronted by a lightweight in-process loopback relay (``127.0.0.1:<port>``)
that speaks **both HTTP/CONNECT and SOCKS5/SOCKS5h** on the same port.
"""

from __future__ import annotations

import asyncio
import atexit
import base64
from collections import OrderedDict
import ipaddress
import logging
import os
import socket
import ssl
import struct
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, unquote, urlparse, urlunparse

log = logging.getLogger("argusai.outbound_proxy")

DEFAULT_PROXY_BYPASS: tuple[str, ...] = ("127.0.0.1", "localhost", "::1")
VALID_PROXY_MODES = frozenset({"direct", "system", "custom"})
VALID_ENDPOINT_PROXY_MODES = frozenset({"inherit", "system", "direct", "custom"})
VALID_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})

# Well-known cloud LLM API hosts appended to shell NO_PROXY so scripts or
# embedded SDK calls don't accidentally break when using an intranet target proxy.
DEFAULT_AI_BYPASS_HOSTS: tuple[str, ...] = (
    "api.openai.com",
    "api.anthropic.com",
    "generativelanguage.googleapis.com",
    "openrouter.ai",
    "api.deepseek.com",
    "dashscope.aliyuncs.com",
    "ark.cn-beijing.volces.com",
    "api.moonshot.cn",
    "open.bigmodel.cn",
    "api.minimaxi.com",
)


@dataclass
class OutboundProxyConfig:
    """Target-facing outbound proxy configuration."""

    mode: str = "direct"  # "direct" | "system" | "custom"
    url: str = ""
    username: str = ""
    password: str = ""
    bypass: list[str] = field(default_factory=lambda: list(DEFAULT_PROXY_BYPASS))
    proxy_dns: bool = True
    apply_to_shell: bool = True
    strict_sandbox_net: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "url": self.url,
            "username": self.username,
            "password": self.password,
            "bypass": list(self.bypass),
            "proxy_dns": bool(self.proxy_dns),
            "apply_to_shell": bool(self.apply_to_shell),
            "strict_sandbox_net": bool(self.strict_sandbox_net),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "OutboundProxyConfig":
        if isinstance(raw, cls):
            return cls(
                mode=normalize_proxy_mode(raw.mode, default="direct"),
                url=str(raw.url or "").strip(),
                username=str(raw.username or ""),
                password=str(raw.password or ""),
                bypass=normalize_bypass_list(raw.bypass),
                proxy_dns=bool(raw.proxy_dns),
                apply_to_shell=bool(raw.apply_to_shell),
                strict_sandbox_net=bool(raw.strict_sandbox_net),
            )
        if not isinstance(raw, dict):
            return cls()
        return cls(
            mode=normalize_proxy_mode(raw.get("mode"), default="direct"),
            url=str(raw.get("url") or "").strip(),
            username=str(raw.get("username") or ""),
            password=str(raw.get("password") or ""),
            bypass=normalize_bypass_list(raw.get("bypass")),
            proxy_dns=bool(raw.get("proxy_dns", True)),
            apply_to_shell=bool(raw.get("apply_to_shell", True)),
            strict_sandbox_net=bool(raw.get("strict_sandbox_net", False)),
        )


@dataclass
class AIProxyConfig:
    """AI endpoint outbound proxy configuration (defaults to OS system proxy)."""

    mode: str = "system"  # "system" | "direct" | "custom"
    url: str = ""
    username: str = ""
    password: str = ""
    bypass: list[str] = field(default_factory=lambda: list(DEFAULT_PROXY_BYPASS))

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "url": self.url,
            "username": self.username,
            "password": self.password,
            "bypass": list(self.bypass),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "AIProxyConfig":
        if isinstance(raw, cls):
            return cls(
                mode=normalize_proxy_mode(raw.mode, default="system"),
                url=str(raw.url or "").strip(),
                username=str(raw.username or ""),
                password=str(raw.password or ""),
                bypass=normalize_bypass_list(raw.bypass),
            )
        if not isinstance(raw, dict):
            return cls()
        return cls(
            mode=normalize_proxy_mode(raw.get("mode"), default="system"),
            url=str(raw.get("url") or "").strip(),
            username=str(raw.get("username") or ""),
            password=str(raw.get("password") or ""),
            bypass=normalize_bypass_list(raw.get("bypass")),
        )


def normalize_proxy_mode(value: Any, *, default: str = "direct") -> str:
    text = str(value or "").strip().lower()
    return text if text in VALID_PROXY_MODES else default


def normalize_endpoint_proxy_mode(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in VALID_ENDPOINT_PROXY_MODES else "inherit"


def normalize_bypass_list(value: Any) -> list[str]:
    """Normalize bypass host/domain/CIDR entries, preserving defaults when omitted."""
    if value is None:
        return list(DEFAULT_PROXY_BYPASS)
    if isinstance(value, str):
        items = [part.strip() for part in value.replace(";", ",").replace("\n", ",").split(",")]
    elif isinstance(value, (list, tuple, set)):
        items = [str(part or "").strip() for part in value]
    else:
        return list(DEFAULT_PROXY_BYPASS)
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not item:
            continue
        low = item.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(item)
    return out


def _rewrite_colon_quad_proxy(text: str) -> str:
    """Normalize residential-proxy ``[scheme://]host:port:user:pass`` into standard URL form."""
    scheme_prefix = ""
    body = text
    if "://" in text:
        scheme_prefix, body = text.split("://", 1)
        scheme_prefix = f"{scheme_prefix}://"
    if "/" in body or body.startswith("["):
        return text
    parts = body.split(":", 3)
    if len(parts) == 4 and parts[0] and "@" not in parts[0] and parts[1].isdigit():
        port_num = int(parts[1])
        if 1 <= port_num <= 65535:
            host, port_s, inline_user, inline_pwd = parts
            auth = f"{quote(inline_user, safe='')}:{quote(inline_pwd, safe='')}@"
            return f"{scheme_prefix}{auth}{host}:{port_s}"
    return text


def build_proxy_url(
    raw_url: str,
    username: str = "",
    password: str = "",
    *,
    proxy_dns: bool = True,
) -> str:
    """Validate and normalize a proxy URL with optional credentials."""
    text = _rewrite_colon_quad_proxy(str(raw_url or "").strip())
    if not text:
        return ""
    if "://" not in text:
        text = f"http://{text}"
    parsed = urlparse(text)
    scheme = (parsed.scheme or "http").lower()
    if scheme == "socks":
        scheme = "socks5h" if proxy_dns else "socks5"
    elif scheme == "socks5" and proxy_dns:
        scheme = "socks5h"
    if scheme not in VALID_PROXY_SCHEMES:
        raise ValueError(f"Unsupported proxy scheme: {scheme!r} (expected http, https, socks5, or socks5h)")
    host = parsed.hostname
    if not host:
        raise ValueError("Proxy URL must include a hostname or IP address")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid proxy port in {raw_url!r}") from exc
    if port is None:
        port = 1080 if scheme.startswith("socks") else (443 if scheme == "https" else 8080)
    if not (1 <= port <= 65535):
        raise ValueError(f"Proxy port out of range: {port}")

    user = unquote(parsed.username) if parsed.username is not None else str(username or "")
    pwd = unquote(parsed.password) if parsed.password is not None else str(password or "")
    host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
    if user or pwd:
        auth = f"{quote(user, safe='')}:{quote(pwd, safe='')}@"
    else:
        auth = ""
    return urlunparse((scheme, f"{auth}{host_fmt}:{port}", "", "", "", ""))


def redact_proxy_url(raw_url: str) -> str:
    """Return a log/UI-safe proxy URL with password masked."""
    text = _rewrite_colon_quad_proxy(str(raw_url or "").strip())
    if not text:
        return ""
    try:
        parsed = urlparse(text if "://" in text else f"http://{text}")
        if not parsed.hostname:
            return text
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        port = f":{parsed.port}" if parsed.port else ""
        if parsed.username is not None or parsed.password is not None:
            user = unquote(parsed.username or "")
            auth = f"{user}:***@" if parsed.password else f"{user}@"
        else:
            auth = ""
        return f"{parsed.scheme}://{auth}{host}{port}"
    except Exception:
        return "***"


def host_matches_bypass(host: str, bypass_rules: list[str] | tuple[str, ...]) -> bool:
    """Return True when ``host`` matches any ``NO_PROXY`` / bypass entry."""
    clean = str(host or "").strip().strip("[]").lower().rstrip(".")
    if not clean:
        return True
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        ip_obj = ipaddress.ip_address(clean)
    except ValueError:
        ip_obj = None

    for raw in bypass_rules or ():
        rule = str(raw or "").strip().lower()
        if not rule or rule == "<-loopback>":
            continue
        if rule == "*":
            return True
        if "/" in rule and ip_obj is not None:
            try:
                if ip_obj in ipaddress.ip_network(rule, strict=False):
                    return True
            except ValueError:
                pass
            continue
        rule_host = rule
        if "://" in rule_host:
            rule_host = (urlparse(rule_host).hostname or "").lower()
        elif ":" in rule_host and not rule_host.startswith("["):
            # Strip optional host:port unless it's a bare IPv6 literal
            try:
                ipaddress.ip_address(rule_host)
            except ValueError:
                rule_host = rule_host.rsplit(":", 1)[0]
        rule_host = rule_host.strip("[]").rstrip(".")
        if not rule_host:
            continue
        if rule_host.startswith("*."):
            suffix = rule_host[1:]  # ".example.com"
            if clean == suffix[1:] or clean.endswith(suffix):
                return True
        elif rule_host.startswith("."):
            if clean == rule_host[1:] or clean.endswith(rule_host):
                return True
        elif clean == rule_host or clean.endswith("." + rule_host):
            return True
    return False


def url_matches_bypass(url: str, bypass_rules: list[str] | tuple[str, ...]) -> bool:
    try:
        parsed = urlparse(url if "://" in url else f"//{url}")
        return host_matches_bypass(parsed.hostname or "", bypass_rules)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# MITM-aware OS System Proxy Detection
# ---------------------------------------------------------------------------

_STATE_LOCK = threading.RLock()
_ACTIVE_MITM_ADDR: tuple[str, int] | None = None
_ACTIVE_MITM_PRE_SNAPSHOT: Any = None
_RUNTIME_OUTBOUND = OutboundProxyConfig()
_RUNTIME_AI = AIProxyConfig()
_RUNTIME_AI_ENDPOINT_HOSTS: tuple[str, ...] = ()
_RUNTIME_GENERATION = 0
_RELAY_CACHE: OrderedDict[tuple[str, tuple[str, ...]], "LocalProxyRelay"] = OrderedDict()


def register_active_mitm_proxy(host: str, port: int, pre_snapshot: Any = None) -> None:
    """Record ArgusAI's live MITM proxy port so AI/target clients never loop into it."""
    global _ACTIVE_MITM_ADDR, _ACTIVE_MITM_PRE_SNAPSHOT
    with _STATE_LOCK:
        norm_host = str(host or "127.0.0.1").strip().lower()
        if norm_host in {"0.0.0.0", "::", "::0", "*"}:
            norm_host = "127.0.0.1"
        _ACTIVE_MITM_ADDR = (norm_host, int(port))
        _ACTIVE_MITM_PRE_SNAPSHOT = pre_snapshot


def clear_active_mitm_proxy() -> None:
    global _ACTIVE_MITM_ADDR, _ACTIVE_MITM_PRE_SNAPSHOT
    with _STATE_LOCK:
        _ACTIVE_MITM_ADDR = None
        _ACTIVE_MITM_PRE_SNAPSHOT = None


def _is_own_mitm_proxy(proxy_url: str) -> bool:
    with _STATE_LOCK:
        mitm = _ACTIVE_MITM_ADDR
    if not mitm or not proxy_url:
        return False
    try:
        parsed = urlparse(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
        host = (parsed.hostname or "").strip("[]").lower()
        port = parsed.port
        if port != mitm[1]:
            return False
        if host in {"127.0.0.1", "localhost", "::1", mitm[0]}:
            return True
    except Exception:
        return False
    return False


def _proxy_url_from_snapshot(snapshot: Any) -> str:
    """Extract an HTTP/HTTPS proxy URL from a saved ``SystemProxySnapshot``."""
    if snapshot is None:
        return ""
    try:
        if getattr(snapshot, "enabled", False) and getattr(snapshot, "server", ""):
            server = str(snapshot.server).strip()
            # Windows ProxyServer may be "http=1.2.3.4:8080;https=1.2.3.4:8080"
            if "=" in server:
                parts = dict(
                    item.split("=", 1)
                    for item in server.split(";")
                    if "=" in item
                )
                for key in ("https", "http", "socks"):
                    val = str(parts.get(key) or "").strip()
                    if val:
                        scheme = "socks5h" if key == "socks" else "http"
                        return build_proxy_url(f"{scheme}://{val}")
            return build_proxy_url(server)
        macos_restore = getattr(snapshot, "macos_restore", None) or []
        for entry in macos_restore:
            if not isinstance(entry, dict):
                continue
            for key in ("https", "http"):
                cfg = entry.get(key)
                if isinstance(cfg, dict) and cfg.get("enabled") and cfg.get("server") and cfg.get("port"):
                    return build_proxy_url(f"http://{cfg['server']}:{cfg['port']}")
    except Exception:
        return ""
    return ""


def resolve_system_proxy_url(*, proxy_dns: bool = True) -> str:
    """Resolve the active OS/env proxy while preventing loops into ArgusAI's MITM proxy."""
    candidates: list[str] = []
    # 1. Explicit process env vars first (e.g. CLI invocation with HTTPS_PROXY)
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = str(os.environ.get(key) or "").strip()
        if val:
            candidates.append(val)
    # 2. OS system proxy settings (macOS SCDynamicStore / Windows Registry)
    try:
        proxies = urllib.request.getproxies() or {}
        for key in ("https", "http", "all", "socks", "socks5", "socks5h"):
            val = str(proxies.get(key) or "").strip()
            if val:
                candidates.append(val)
    except Exception:
        pass

    for raw in candidates:
        try:
            url = build_proxy_url(raw, proxy_dns=proxy_dns)
        except ValueError:
            continue
        if _is_own_mitm_proxy(url):
            # System proxy currently points at ArgusAI's own MITM proxy.
            # Fall back to whatever upstream system proxy was active BEFORE MITM took over!
            with _STATE_LOCK:
                pre_snap = _ACTIVE_MITM_PRE_SNAPSHOT
            fallback = _proxy_url_from_snapshot(pre_snap)
            if fallback and not _is_own_mitm_proxy(fallback):
                return fallback
            continue
        return url
    return ""


# ---------------------------------------------------------------------------
# Pure-Python Local Dual-Protocol Loopback Proxy Relay (HTTP/CONNECT + SOCKS5h)
# ---------------------------------------------------------------------------

def _parse_upstream(url: str) -> tuple[str, str, int, str, str]:
    parsed = urlparse(url)
    scheme = (parsed.scheme or "http").lower()
    host = parsed.hostname or ""
    port = parsed.port or (1080 if scheme.startswith("socks") else (443 if scheme == "https" else 8080))
    user = unquote(parsed.username or "")
    pwd = unquote(parsed.password or "")
    return scheme, host, port, user, pwd


async def _open_via_upstream(
    upstream_url: str,
    target_host: str,
    target_port: int,
    *,
    timeout: float = 15.0,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Open a TCP stream to ``(target_host, target_port)`` tunneled via ``upstream_url``."""
    from argusai.core.infra.tls import create_tls_context

    scheme, up_host, up_port, user, pwd = _parse_upstream(upstream_url)
    ssl_ctx = create_tls_context() if scheme == "https" else None
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(up_host, up_port, ssl=ssl_ctx, server_hostname=up_host if ssl_ctx else None),
        timeout=timeout,
    )
    try:
        if scheme in {"http", "https"}:
            target_fmt = f"[{target_host}]" if ":" in target_host and not target_host.startswith("[") else target_host
            lines = [
                f"CONNECT {target_fmt}:{target_port} HTTP/1.1",
                f"Host: {target_fmt}:{target_port}",
                "Proxy-Connection: Keep-Alive",
            ]
            if user or pwd:
                token = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
                lines.append(f"Proxy-Authorization: Basic {token}")
            req = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
            writer.write(req)
            await writer.drain()
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=timeout)
            status_line = head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
            parts = status_line.split(" ", 2)
            code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
            if code != 200:
                raise OSError(f"Upstream HTTP CONNECT failed: {status_line}")
            return reader, writer

        if scheme in {"socks5", "socks5h"}:
            methods = b"\x00\x02" if (user or pwd) else b"\x00"
            writer.write(b"\x05" + bytes([len(methods)]) + methods)
            await writer.drain()
            resp = await asyncio.wait_for(reader.readexactly(2), timeout=timeout)
            if resp[0] != 5:
                raise OSError(f"Invalid SOCKS5 version from upstream: {resp[0]}")
            chosen = resp[1]
            if chosen == 0xFF:
                raise OSError("Upstream SOCKS5 proxy rejected authentication methods")
            if chosen == 0x02:
                ub = user.encode("utf-8")
                pb = pwd.encode("utf-8")
                writer.write(b"\x01" + bytes([len(ub)]) + ub + bytes([len(pb)]) + pb)
                await writer.drain()
                auth_resp = await asyncio.wait_for(reader.readexactly(2), timeout=timeout)
                if auth_resp[1] != 0:
                    raise OSError("Upstream SOCKS5 authentication failed")
            elif chosen != 0x00:
                raise OSError(f"Unsupported SOCKS5 auth method: {chosen}")

            addr_payload: bytes
            atyp: int
            ip_parsed = None
            try:
                ip_parsed = ipaddress.ip_address(target_host.strip("[]"))
            except ValueError:
                ip_parsed = None

            if ip_parsed is not None:
                if ip_parsed.version == 4:
                    atyp = 0x01
                    addr_payload = ip_parsed.packed
                else:
                    atyp = 0x04
                    addr_payload = ip_parsed.packed
            elif scheme == "socks5":
                # Local DNS resolution requested explicitly (socks5:// without h)
                loop = asyncio.get_running_loop()
                infos = await asyncio.wait_for(
                    loop.getaddrinfo(target_host, target_port, type=socket.SOCK_STREAM),
                    timeout=timeout,
                )
                resolved_ip = ipaddress.ip_address(infos[0][4][0])
                atyp = 0x01 if resolved_ip.version == 4 else 0x04
                addr_payload = resolved_ip.packed
            else:
                # socks5h:// — remote DNS resolution (no local DNS leak!)
                hb = target_host.encode("idna")
                if len(hb) > 255:
                    raise ValueError("Target hostname too long for SOCKS5")
                atyp = 0x03
                addr_payload = bytes([len(hb)]) + hb

            writer.write(b"\x05\x01\x00" + bytes([atyp]) + addr_payload + struct.pack("!H", int(target_port)))
            await writer.drain()
            reply = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
            if reply[0] != 5 or reply[1] != 0:
                raise OSError(f"Upstream SOCKS5 CONNECT failed (code={reply[1]})")
            rep_atyp = reply[3]
            if rep_atyp == 0x01:
                await asyncio.wait_for(reader.readexactly(6), timeout=timeout)
            elif rep_atyp == 0x04:
                await asyncio.wait_for(reader.readexactly(18), timeout=timeout)
            elif rep_atyp == 0x03:
                dlen = (await asyncio.wait_for(reader.readexactly(1), timeout=timeout))[0]
                await asyncio.wait_for(reader.readexactly(dlen + 2), timeout=timeout)
            return reader, writer

        raise ValueError(f"Unsupported upstream proxy scheme: {scheme}")
    except Exception:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        raise


async def _pipe_bidirectional(
    r1: asyncio.StreamReader,
    w1: asyncio.StreamWriter,
    r2: asyncio.StreamReader,
    w2: asyncio.StreamWriter,
) -> None:
    async def _copy(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        try:
            while True:
                chunk = await src.read(65536)
                if not chunk:
                    break
                dst.write(chunk)
                await dst.drain()
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            try:
                if dst.can_write_eof():
                    dst.write_eof()
            except Exception:
                pass

    t1 = asyncio.create_task(_copy(r1, w2))
    t2 = asyncio.create_task(_copy(r2, w1))
    try:
        await asyncio.gather(t1, t2)
    finally:
        for t in (t1, t2):
            if not t.done():
                t.cancel()
        for w in (w1, w2):
            try:
                w.close()
            except Exception:
                pass


class LocalProxyRelay:
    """In-process loopback dual-protocol proxy (HTTP/CONNECT + SOCKS5h) forwarding to an upstream proxy."""

    def __init__(self, upstream_url: str, bypass: list[str] | tuple[str, ...] = DEFAULT_PROXY_BYPASS) -> None:
        self.upstream_url = upstream_url
        self.bypass = tuple(bypass)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.AbstractServer | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._start_error: Exception | None = None
        self.host = "127.0.0.1"
        self.port = 0

    @property
    def http_url(self) -> str:
        return f"http://{self.host}:{self.port}" if self.port else ""

    @property
    def socks5h_url(self) -> str:
        return f"socks5h://{self.host}:{self.port}" if self.port else ""

    def start(self) -> int:
        if self.port and self._thread and self._thread.is_alive():
            return self.port
        self._ready.clear()
        self._start_error = None
        self._thread = threading.Thread(target=self._run_thread, name="argusai-proxy-relay", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=5.0):
            raise RuntimeError("Local proxy relay timed out while starting")
        if self._start_error is not None:
            raise self._start_error
        return self.port

    def stop(self) -> None:
        loop = self._loop
        server = self._server
        if loop and loop.is_running():
            async def _shutdown() -> None:
                if server is not None:
                    server.close()
                    try:
                        await server.wait_closed()
                    except Exception:
                        pass
                loop.stop()

            try:
                asyncio.run_coroutine_threadsafe(_shutdown(), loop)
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self.port = 0
        self._server = None
        self._loop = None

    def _run_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            server = loop.run_until_complete(asyncio.start_server(self._handle_client, self.host, 0))
            self._server = server
            sock = server.sockets[0]
            self.port = int(sock.getsockname()[1])
        except Exception as exc:
            self._start_error = exc
            self._ready.set()
            loop.close()
            return
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            loop.close()

    async def _connect_target(self, host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if host_matches_bypass(host, self.bypass):
            return await asyncio.wait_for(asyncio.open_connection(host, port), timeout=15.0)
        return await _open_via_upstream(self.upstream_url, host, port, timeout=20.0)

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            first = await asyncio.wait_for(reader.readexactly(1), timeout=15.0)
            if first == b"\x05":
                await self._handle_socks5(reader, writer)
            else:
                await self._handle_http(first, reader, writer)
        except Exception:
            try:
                writer.close()
            except Exception:
                pass

    async def _handle_socks5(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nmethods = (await asyncio.wait_for(reader.readexactly(1), timeout=10.0))[0]
        await asyncio.wait_for(reader.readexactly(nmethods), timeout=10.0)
        writer.write(b"\x05\x00")
        await writer.drain()

        hdr = await asyncio.wait_for(reader.readexactly(4), timeout=10.0)
        ver, cmd, _, atyp = hdr
        if ver != 5 or cmd != 1:
            writer.write(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
            writer.close()
            return

        if atyp == 0x01:
            raw_addr = await asyncio.wait_for(reader.readexactly(4), timeout=10.0)
            target_host = socket.inet_ntop(socket.AF_INET, raw_addr)
        elif atyp == 0x04:
            raw_addr = await asyncio.wait_for(reader.readexactly(16), timeout=10.0)
            target_host = socket.inet_ntop(socket.AF_INET6, raw_addr)
        elif atyp == 0x03:
            dlen = (await asyncio.wait_for(reader.readexactly(1), timeout=10.0))[0]
            target_host = (await asyncio.wait_for(reader.readexactly(dlen), timeout=10.0)).decode("utf-8", errors="replace")
        else:
            writer.write(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
            writer.close()
            return
        target_port = struct.unpack("!H", await asyncio.wait_for(reader.readexactly(2), timeout=10.0))[0]

        try:
            up_reader, up_writer = await self._connect_target(target_host, target_port)
        except Exception:
            writer.write(b"\x05\x05\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
            writer.close()
            return

        writer.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
        await writer.drain()
        await _pipe_bidirectional(reader, writer, up_reader, up_writer)

    async def _handle_http(
        self,
        first_byte: bytes,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        rest = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15.0)
        head = first_byte + rest
        lines = head.decode("latin-1", errors="replace").split("\r\n")
        req_line = lines[0]
        parts = req_line.split(" ")
        if len(parts) < 3:
            writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            return
        method, target, version = parts[0], parts[1], parts[2]

        if method.upper() == "CONNECT":
            if target.startswith("["):
                host_part, _, port_part = target[1:].partition("]:")
                target_host = host_part
                target_port = int(port_part or 443)
            else:
                target_host, _, port_part = target.rpartition(":")
                target_port = int(port_part or 443)
            try:
                up_reader, up_writer = await self._connect_target(target_host, target_port)
            except Exception as exc:
                msg = f"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n{exc}".encode("latin-1", errors="replace")
                writer.write(msg)
                await writer.drain()
                writer.close()
                return
            writer.write(f"{version} 200 Connection Established\r\n\r\n".encode("latin-1"))
            await writer.drain()
            await _pipe_bidirectional(reader, writer, up_reader, up_writer)
            return

        # Plain HTTP proxy request (e.g. GET http://example.com/path HTTP/1.1)
        parsed = urlparse(target)
        target_host = parsed.hostname or ""
        target_port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if not target_host:
            for hline in lines[1:]:
                if hline.lower().startswith("host:"):
                    hval = hline.split(":", 1)[1].strip()
                    if ":" in hval and not hval.startswith("["):
                        target_host, p_s = hval.rsplit(":", 1)
                        try:
                            target_port = int(p_s)
                        except ValueError:
                            pass
                    else:
                        target_host = hval.strip("[]")
                    break
        if not target_host:
            writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            return

        bypassed = host_matches_bypass(target_host, self.bypass)
        up_scheme, up_host, up_port, up_user, up_pwd = _parse_upstream(self.upstream_url)

        if not bypassed and up_scheme in {"http", "https"}:
            # Forward HTTP proxy request directly to upstream HTTP/HTTPS proxy
            from argusai.core.infra.tls import create_tls_context

            ssl_ctx = create_tls_context() if up_scheme == "https" else None
            try:
                up_reader, up_writer = await asyncio.wait_for(
                    asyncio.open_connection(up_host, up_port, ssl=ssl_ctx, server_hostname=up_host if ssl_ctx else None),
                    timeout=20.0,
                )
            except Exception as exc:
                writer.write(f"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n{exc}".encode("latin-1", errors="replace"))
                await writer.drain()
                writer.close()
                return
            out_headers = [
                h for h in lines[1:]
                if h and not h.lower().startswith(("proxy-authorization:", "proxy-connection:", "connection:"))
            ]
            out_headers.append("Proxy-Connection: close")
            out_headers.append("Connection: close")
            if up_user or up_pwd:
                token = base64.b64encode(f"{up_user}:{up_pwd}".encode("utf-8")).decode("ascii")
                out_headers.append(f"Proxy-Authorization: Basic {token}")
            rebuilt = ("\r\n".join([req_line, *out_headers]) + "\r\n\r\n").encode("latin-1")
            up_writer.write(rebuilt)
            await up_writer.drain()
            await _pipe_bidirectional(reader, writer, up_reader, up_writer)
            return

        # Direct (bypassed) OR upstream SOCKS5/SOCKS5h: open TCP tunnel and send origin-form request
        try:
            up_reader, up_writer = await self._connect_target(target_host, target_port)
        except Exception as exc:
            writer.write(f"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n{exc}".encode("latin-1", errors="replace"))
            await writer.drain()
            writer.close()
            return
        origin_path = (parsed.path or "/") + (("?" + parsed.query) if parsed.query else "")
        out_headers = [
            h for h in lines[1:]
            if h and not h.lower().startswith(("proxy-connection:", "proxy-authorization:", "connection:"))
        ]
        out_headers.append("Connection: close")
        if not any(h.lower().startswith("host:") for h in out_headers):
            host_hdr = f"{target_host}:{target_port}" if target_port not in {80, 443} else target_host
            out_headers.insert(0, f"Host: {host_hdr}")
        rebuilt = ("\r\n".join([f"{method} {origin_path} {version}", *out_headers]) + "\r\n\r\n").encode("latin-1")
        up_writer.write(rebuilt)
        await up_writer.drain()
        await _pipe_bidirectional(reader, writer, up_reader, up_writer)


def _shutdown_all_relays() -> None:
    with _STATE_LOCK:
        relays = list(_RELAY_CACHE.values())
        _RELAY_CACHE.clear()
    for relay in relays:
        try:
            relay.stop()
        except Exception:
            pass


atexit.register(_shutdown_all_relays)


def _get_or_start_relay(upstream_url: str, bypass: tuple[str, ...]) -> LocalProxyRelay:
    key = (upstream_url, bypass)
    with _STATE_LOCK:
        existing = _RELAY_CACHE.get(key)
        if existing is not None:
            if existing.port and existing._thread is not None and existing._thread.is_alive():
                _RELAY_CACHE.move_to_end(key)
                return existing
            _RELAY_CACHE.pop(key, None)
            try:
                existing.stop()
            except Exception:
                pass
        # Keep relay cache small with LRU eviction so reconfiguring proxy cleans up old sockets
        while len(_RELAY_CACHE) >= 4:
            _old_key, old_relay = _RELAY_CACHE.popitem(last=False)
            try:
                old_relay.stop()
            except Exception:
                pass
        relay = LocalProxyRelay(upstream_url, bypass)
        relay.start()
        _RELAY_CACHE[key] = relay
        return relay


# ---------------------------------------------------------------------------
# Runtime Configuration & Resolution Helpers
# ---------------------------------------------------------------------------

def configure_runtime_proxies(
    outbound: OutboundProxyConfig | dict[str, Any] | None = None,
    ai: AIProxyConfig | dict[str, Any] | None = None,
    *,
    ai_endpoint_hosts: list[str] | tuple[str, ...] | None = None,
) -> None:
    """Update the process-wide runtime proxy policy (called by SettingsManager)."""
    global _RUNTIME_OUTBOUND, _RUNTIME_AI, _RUNTIME_AI_ENDPOINT_HOSTS, _RUNTIME_GENERATION
    with _STATE_LOCK:
        if outbound is not None:
            _RUNTIME_OUTBOUND = OutboundProxyConfig.from_dict(outbound)
        if ai is not None:
            _RUNTIME_AI = AIProxyConfig.from_dict(ai)
        if ai_endpoint_hosts is not None:
            hosts: list[str] = []
            seen: set[str] = set()
            for item in ai_endpoint_hosts:
                text = str(item or "").strip()
                if not text:
                    continue
                h = (urlparse(text if "://" in text else f"//{text}").hostname or "").strip().lower()
                if h and h not in seen:
                    seen.add(h)
                    hosts.append(h)
            _RUNTIME_AI_ENDPOINT_HOSTS = tuple(hosts)
        _RUNTIME_GENERATION += 1


def runtime_proxy_generation() -> int:
    with _STATE_LOCK:
        return _RUNTIME_GENERATION


def get_runtime_outbound_config() -> OutboundProxyConfig:
    with _STATE_LOCK:
        return OutboundProxyConfig.from_dict(_RUNTIME_OUTBOUND)


def get_runtime_ai_config() -> AIProxyConfig:
    with _STATE_LOCK:
        return AIProxyConfig.from_dict(_RUNTIME_AI)


def get_shell_bypass_list(cfg: OutboundProxyConfig | None = None) -> list[str]:
    """Bypass list for injected shell environments (user bypass + AI endpoint hosts)."""
    effective = cfg or get_runtime_outbound_config()
    with _STATE_LOCK:
        ai_hosts = list(_RUNTIME_AI_ENDPOINT_HOSTS)
    merged: list[str] = []
    seen: set[str] = set()
    for item in [*DEFAULT_PROXY_BYPASS, *(effective.bypass or []), *ai_hosts, *DEFAULT_AI_BYPASS_HOSTS]:
        low = str(item or "").strip().lower()
        if not low or low in seen:
            continue
        seen.add(low)
        merged.append(str(item).strip())
    return merged


def resolve_target_upstream_url(
    override_proxy: str | None = None,
    cfg: OutboundProxyConfig | None = None,
) -> tuple[str, tuple[str, ...]]:
    """Resolve effective target upstream proxy URL and bypass tuple.

    ``override_proxy`` semantics:
    - ``None`` / ``""``: inherit global ``OutboundProxyConfig``.
    - ``"direct"`` / ``"none"`` / ``"off"``: force direct connection.
    - ``"system"``: use MITM-safe OS/env system proxy.
    - Otherwise: explicit proxy URL string.
    """
    effective = cfg or get_runtime_outbound_config()
    bypass = tuple(normalize_bypass_list(effective.bypass))
    ov = str(override_proxy or "").strip()
    if ov:
        low = ov.lower()
        if low in {"direct", "none", "off"}:
            return "", bypass
        if low == "system":
            return resolve_system_proxy_url(proxy_dns=effective.proxy_dns), bypass
        return build_proxy_url(ov, proxy_dns=effective.proxy_dns), bypass

    if effective.mode == "direct":
        return "", bypass
    if effective.mode == "system":
        return resolve_system_proxy_url(proxy_dns=effective.proxy_dns), bypass
    if effective.mode == "custom" and effective.url:
        try:
            return build_proxy_url(
                effective.url,
                effective.username,
                effective.password,
                proxy_dns=effective.proxy_dns,
            ), bypass
        except ValueError as exc:
            log.warning("Invalid outbound_proxy URL %r: %s", redact_proxy_url(effective.url), exc)
            return "", bypass
    return "", bypass


def get_target_proxy_relay(
    override_proxy: str | None = None,
    cfg: OutboundProxyConfig | None = None,
) -> LocalProxyRelay | None:
    """Return a running loopback relay for target outbound traffic, or None when direct."""
    upstream, bypass = resolve_target_upstream_url(override_proxy=override_proxy, cfg=cfg)
    if not upstream:
        return None
    return _get_or_start_relay(upstream, bypass)


def get_target_proxy_http_url(
    override_proxy: str | None = None,
    cfg: OutboundProxyConfig | None = None,
) -> str | None:
    relay = get_target_proxy_relay(override_proxy=override_proxy, cfg=cfg)
    return relay.http_url if relay is not None else None


def get_target_proxy_socks_url(
    override_proxy: str | None = None,
    cfg: OutboundProxyConfig | None = None,
) -> str | None:
    relay = get_target_proxy_relay(override_proxy=override_proxy, cfg=cfg)
    return relay.socks5h_url if relay is not None else None


def get_target_playwright_proxy(
    override_proxy: str | None = None,
    cfg: OutboundProxyConfig | None = None,
) -> dict[str, str] | None:
    """Return Playwright ``proxy={server, bypass}`` dict or None when direct."""
    effective = cfg or get_runtime_outbound_config()
    relay = get_target_proxy_relay(override_proxy=override_proxy, cfg=effective)
    if relay is None:
        return None
    bypass = ",".join(normalize_bypass_list(effective.bypass))
    out = {"server": relay.http_url}
    if bypass:
        out["bypass"] = bypass
    return out


def resolve_ai_upstream_url(
    endpoint: Any = None,
    cfg: AIProxyConfig | None = None,
) -> tuple[str, tuple[str, ...]]:
    """Resolve effective proxy URL for an AI endpoint without touching target outbound proxy."""
    effective = cfg or get_runtime_ai_config()
    bypass = tuple(normalize_bypass_list(effective.bypass))
    ep_mode = normalize_endpoint_proxy_mode(getattr(endpoint, "proxy_mode", "inherit") if endpoint is not None else "inherit")
    ep_url = str(getattr(endpoint, "proxy_url", "") or "").strip() if endpoint is not None else ""

    mode = effective.mode if ep_mode == "inherit" else ep_mode
    if mode == "direct":
        return "", bypass
    if mode == "system":
        return resolve_system_proxy_url(proxy_dns=True), bypass
    if mode == "custom":
        raw_url = ep_url if ep_mode == "custom" else effective.url
        user = "" if ep_mode == "custom" else effective.username
        pwd = "" if ep_mode == "custom" else effective.password
        if not raw_url:
            return "", bypass
        try:
            return build_proxy_url(raw_url, user, pwd, proxy_dns=True), bypass
        except ValueError as exc:
            log.warning("Invalid AI proxy URL %r: %s", redact_proxy_url(raw_url), exc)
            return "", bypass
    return "", bypass


def get_ai_proxy_http_url(
    endpoint: Any = None,
    cfg: AIProxyConfig | None = None,
) -> str | None:
    """Return an httpx-ready proxy URL for an AI endpoint (bridging SOCKS5/bypass via relay)."""
    upstream, bypass = resolve_ai_upstream_url(endpoint=endpoint, cfg=cfg)
    if not upstream:
        return None
    # Check if the endpoint's own base_url is bypassed (e.g. local Ollama on 127.0.0.1:11434)
    base_url = str(getattr(endpoint, "base_url", "") or "").strip() if endpoint is not None else ""
    if base_url and url_matches_bypass(base_url, bypass):
        return None
    # Bridge via local loopback relay so socks5:// / socks5h:// and bypass work without socksio!
    relay = _get_or_start_relay(upstream, bypass)
    return relay.http_url


async def open_proxied_connection(
    host: str,
    port: int,
    *,
    ssl_ctx: ssl.SSLContext | None = None,
    server_hostname: str | None = None,
    timeout: float = 10.0,
    proxy_override: str | None = None,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Open a raw TCP (or TLS-over-TCP) connection, honoring target outbound proxy."""
    upstream, bypass = resolve_target_upstream_url(override_proxy=proxy_override)
    if not upstream or host_matches_bypass(host, bypass):
        return await asyncio.wait_for(
            asyncio.open_connection(
                host,
                port,
                ssl=ssl_ctx,
                server_hostname=server_hostname if ssl_ctx else None,
            ),
            timeout=timeout,
        )
    reader, writer = await _open_via_upstream(upstream, host, port, timeout=timeout)
    if ssl_ctx is not None:
        try:
            await asyncio.wait_for(
                writer.start_tls(ssl_ctx, server_hostname=server_hostname or host),
                timeout=timeout,
            )
        except Exception:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            raise
    return reader, writer


def create_proxied_socket(
    host: str,
    port: int,
    *,
    timeout: float = 10.0,
    proxy_override: str | None = None,
) -> socket.socket:
    """Open a blocking TCP socket, tunneling via target outbound proxy relay when active."""
    upstream, bypass = resolve_target_upstream_url(override_proxy=proxy_override)
    if not upstream or host_matches_bypass(host, bypass):
        return socket.create_connection((host, port), timeout=timeout)
    relay = get_target_proxy_relay(override_proxy=proxy_override)
    if relay is None or not relay.port:
        return socket.create_connection((host, port), timeout=timeout)

    def _recv_exact(sock: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("Unexpected EOF during SOCKS5 handshake")
            buf.extend(chunk)
        return bytes(buf)

    sock = socket.create_connection((relay.host, relay.port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        sock.sendall(b"\x05\x01\x00")
        greeting = _recv_exact(sock, 2)
        if greeting != b"\x05\x00":
            raise ConnectionError(f"Local proxy relay rejected SOCKS5 greeting: {greeting!r}")
        addr_payload: bytes
        try:
            ip_obj = ipaddress.ip_address(host.strip("[]"))
            if isinstance(ip_obj, ipaddress.IPv4Address):
                addr_payload = b"\x01" + ip_obj.packed
            else:
                addr_payload = b"\x04" + ip_obj.packed
        except ValueError:
            host_b = host.encode("idna")
            addr_payload = b"\x03" + bytes([len(host_b)]) + host_b
        sock.sendall(b"\x05\x01\x00" + addr_payload + struct.pack("!H", int(port)))
        rep = _recv_exact(sock, 4)
        if len(rep) < 4 or rep[0] != 5 or rep[1] != 0:
            raise ConnectionError(f"Proxy SOCKS5 CONNECT failed (status={rep[1] if len(rep) > 1 else -1})")
        atyp = rep[3]
        if atyp == 1:
            _recv_exact(sock, 6)
        elif atyp == 4:
            _recv_exact(sock, 18)
        elif atyp == 3:
            alen = _recv_exact(sock, 1)[0]
            _recv_exact(sock, alen + 2)
        return sock
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


def outbound_proxy_status_summary(cfg: OutboundProxyConfig | None = None) -> dict[str, Any]:
    """Return a UI-friendly redacted summary of current outbound proxy status."""
    effective = cfg or get_runtime_outbound_config()
    upstream, bypass = resolve_target_upstream_url(cfg=effective)
    return {
        "mode": effective.mode,
        "active": bool(upstream),
        "proxy_redacted": redact_proxy_url(upstream) if upstream else "",
        "proxy_dns": effective.proxy_dns,
        "apply_to_shell": effective.apply_to_shell,
        "strict_sandbox_net": effective.strict_sandbox_net,
        "bypass": list(bypass),
    }


async def test_outbound_proxy(
    raw_cfg: OutboundProxyConfig | dict[str, Any] | None = None,
    *,
    probe_url: str = "https://api.ipify.org?format=json",
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Verify proxy reachability and report observed egress IP through the relay."""
    import httpx

    cfg = OutboundProxyConfig.from_dict(raw_cfg) if raw_cfg is not None else get_runtime_outbound_config()
    started = time.perf_counter()
    try:
        upstream, bypass = resolve_target_upstream_url(cfg=cfg)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    if cfg.mode == "direct":
        return {
            "ok": True,
            "mode": "direct",
            "active": False,
            "proxy_redacted": "",
            "latency_ms": 0,
            "exit_ip": "",
            "egress_ip": "",
        }
    if not upstream:
        return {
            "ok": False,
            "mode": cfg.mode,
            "active": False,
            "error": "No system proxy detected" if cfg.mode == "system" else "Proxy URL is empty",
        }

    redacted = redact_proxy_url(upstream)
    relay = LocalProxyRelay(upstream, bypass)
    try:
        relay.start()
        async with httpx.AsyncClient(
            proxy=relay.http_url,
            trust_env=False,
            timeout=timeout,
            follow_redirects=True,
        ) as client:
            resp = await client.get(probe_url)
        latency_ms = int((time.perf_counter() - started) * 1000)
        exit_ip = ""
        try:
            body = resp.json()
            if isinstance(body, dict) and body.get("ip"):
                exit_ip = str(body["ip"]).strip()
        except Exception:
            text = (resp.text or "").strip()
            if text and len(text) <= 64:
                exit_ip = text
        return {
            "ok": resp.status_code < 400,
            "mode": cfg.mode,
            "active": True,
            "proxy_redacted": redacted,
            "status_code": resp.status_code,
            "latency_ms": latency_ms,
            "exit_ip": exit_ip,
            "egress_ip": exit_ip,
            "error": "" if resp.status_code < 400 else f"HTTP {resp.status_code}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "mode": cfg.mode,
            "active": False,
            "proxy_redacted": redacted,
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "error": str(exc),
        }
    finally:
        relay.stop()

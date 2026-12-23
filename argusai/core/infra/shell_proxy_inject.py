"""Transparent default proxy injection for sandboxed shells, Python, Node, Java, and CLI tools.

When ArgusAI's target outbound proxy is enabled (``apply_to_shell=True``), this
module prepares an isolated injection bundle inside the sandbox workspace (or a
shared runtime directory) and mutates **only the child process environment** (never
the main ArgusAI process):

1. Dual-case ``HTTP_PROXY`` / ``HTTPS_PROXY`` / ``ALL_PROXY`` / ``NO_PROXY`` pointing
   to ArgusAI's local loopback dual-protocol relay (``127.0.0.1:<port>``).
2. Python ``sitecustomize.py`` snippet that hooks ``socket.socket.connect``,
   ``connect_ex``, ``getaddrinfo``, and ``gethostbyname`` via pure-stdlib SOCKS5h
   (with synthetic RFC 2544 ``198.18.0.0/15`` DNS deferral to prevent local DNS leaks!).
3. Node.js ``--require`` preload hook (``node_proxy_hook.cjs``) + ``NODE_USE_ENV_PROXY=1``.
4. ``JAVA_TOOL_OPTIONS`` SOCKS/HTTP proxy properties and ``CURL_HOME/.curlrc``.
5. ``PATH``-prepended cross-platform shims (``curl``, ``ssh``, ``scp``, ``nmap``,
   ``nc``, ``ncat``, ``dig``, ``nslookup``, ``whois``, ``ping``) backed by a small
   pure-Python helper script so DNS-over-TCP, whois, SSH ProxyCommand, and TCP ping
   all traverse the outbound proxy without leaking local UDP/ICMP/raw TCP.
6. Optional macOS ``sandbox-exec`` Seatbelt wrapper when ``strict_sandbox_net=True``
   to enforce kernel-level fail-closed network isolation to ``localhost:<relay_port>``.
"""

from __future__ import annotations

import logging
import os
import platform
import shutil
import sys
from pathlib import Path
from typing import Any

from argusai.core.infra.outbound_proxy import (
    OutboundProxyConfig,
    get_runtime_outbound_config,
    get_shell_bypass_list,
    get_target_proxy_relay,
)

log = logging.getLogger("argusai.shell_proxy_inject")

PROXY_INJECT_DIRNAME = ".proxy-inject"

# Python sitecustomize hook appended into sandbox .python-sitecustomize/sitecustomize.py.
# Pure stdlib only — zero third-party packages required inside any sandbox venv.
PYTHON_PROXY_SITECUSTOMIZE_SNIPPET = r'''
# --- ArgusAI Outbound Proxy Socket & DNS Hook (active only when env is set) ---
def _argusai_install_outbound_proxy_hook():
    import ipaddress as _ipaddress
    import os as _os
    import socket as _socket
    import struct as _struct
    import threading as _threading

    proxy_host = (_os.environ.get("ARGUSAI_OUTBOUND_PROXY_HOST") or "").strip()
    proxy_port_s = (_os.environ.get("ARGUSAI_OUTBOUND_PROXY_PORT") or "").strip()
    if not proxy_host or not proxy_port_s:
        return
    try:
        proxy_port = int(proxy_port_s)
    except ValueError:
        return
    if getattr(_socket.socket, "_argusai_proxy_hooked", False):
        return

    raw_bypass = _os.environ.get("ARGUSAI_OUTBOUND_PROXY_BYPASS") or "127.0.0.1,localhost,::1"
    bypass_rules = [p.strip().lower() for p in raw_bypass.replace(";", ",").split(",") if p.strip()]
    proxy_dns = (_os.environ.get("ARGUSAI_OUTBOUND_PROXY_DNS", "1") != "0")

    def _is_bypassed(host):
        clean = str(host or "").strip().strip("[]").lower().rstrip(".")
        if not clean or clean in {"127.0.0.1", "localhost", "::1", "0.0.0.0", proxy_host.lower()}:
            return True
        ip_obj = None
        try:
            ip_obj = _ipaddress.ip_address(clean)
            if ip_obj.is_loopback:
                return True
        except ValueError:
            ip_obj = None
        for rule in bypass_rules:
            if rule == "*":
                return True
            if "/" in rule and ip_obj is not None:
                try:
                    if ip_obj in _ipaddress.ip_network(rule, strict=False):
                        return True
                except ValueError:
                    pass
                continue
            r = rule.lstrip("*").strip("[]").rstrip(".")
            if not r:
                continue
            if r.startswith("."):
                if clean == r[1:] or clean.endswith(r):
                    return True
            elif clean == r or clean.endswith("." + r):
                return True
        return False

    # Synthetic 198.18.0.0/15 (RFC 2544 benchmark range) table for remote DNS deferral
    _dns_lock = _threading.Lock()
    _host_to_synth = {}
    _synth_to_host = {}
    _next_id = [1]

    def _alloc_synth_ip(hostname):
        low = hostname.lower()
        with _dns_lock:
            existing = _host_to_synth.get(low)
            if existing:
                return existing
            idx = _next_id[0]
            _next_id[0] = (idx % 65000) + 1
            ip = f"198.18.{(idx >> 8) & 0xFF}.{idx & 0xFF}"
            _host_to_synth[low] = ip
            _synth_to_host[ip] = hostname
            return ip

    def _resolve_synth(addr):
        with _dns_lock:
            return _synth_to_host.get(str(addr))

    _orig_getaddrinfo = _socket.getaddrinfo
    _orig_gethostbyname = _socket.gethostbyname
    _orig_connect = _socket.socket.connect
    _orig_connect_ex = _socket.socket.connect_ex

    def _argusai_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        if proxy_dns and isinstance(host, str) and host and not _is_bypassed(host):
            try:
                _ipaddress.ip_address(host.strip("[]"))
            except ValueError:
                if family in (0, _socket.AF_UNSPEC, _socket.AF_INET) and type in (0, _socket.SOCK_STREAM):
                    p = 0
                    if isinstance(port, int):
                        p = port
                    elif isinstance(port, str) and port.isdigit():
                        p = int(port)
                    elif isinstance(port, str) and port:
                        try:
                            p = _socket.getservbyname(port)
                        except OSError:
                            p = 0
                    synth = _alloc_synth_ip(host)
                    return [(_socket.AF_INET, _socket.SOCK_STREAM, _socket.IPPROTO_TCP, "", (synth, p))]
                if family == _socket.AF_INET6 and type in (0, _socket.SOCK_STREAM):
                    raise _socket.gaierror(_socket.EAI_NONAME, "IPv6 resolution deferred to outbound proxy")
        return _orig_getaddrinfo(host, port, family, type, proto, flags)

    def _argusai_gethostbyname(hostname):
        if proxy_dns and isinstance(hostname, str) and hostname and not _is_bypassed(hostname):
            try:
                _ipaddress.ip_address(hostname.strip("[]"))
            except ValueError:
                return _alloc_synth_ip(hostname)
        return _orig_gethostbyname(hostname)

    def _recv_exact(sock, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("Unexpected EOF from local proxy relay")
            buf.extend(chunk)
        return bytes(buf)

    def _socks5_connect(sock, host, port):
        orig_timeout = sock.gettimeout()
        was_nonblocking = orig_timeout == 0.0
        try:
            if was_nonblocking:
                sock.settimeout(15.0)
            _orig_connect(sock, (proxy_host, proxy_port))
            sock.sendall(b"\x05\x01\x00")
            ver_rep = _recv_exact(sock, 2)
            if ver_rep[0] != 5 or ver_rep[1] != 0:
                raise OSError("SOCKS5 handshake rejected by local proxy relay")
            ip_obj = None
            try:
                ip_obj = _ipaddress.ip_address(str(host).strip("[]"))
            except ValueError:
                ip_obj = None
            if ip_obj is not None:
                atyp = 1 if ip_obj.version == 4 else 4
                addr_bytes = ip_obj.packed
            else:
                hb = str(host).encode("idna")
                atyp = 3
                addr_bytes = bytes([len(hb)]) + hb
            sock.sendall(b"\x05\x01\x00" + bytes([atyp]) + addr_bytes + _struct.pack("!H", int(port)))
            rep = _recv_exact(sock, 4)
            if rep[0] != 5 or rep[1] != 0:
                raise OSError(f"Outbound proxy CONNECT failed (code={rep[1]}) for {host}:{port}")
            rep_atyp = rep[3]
            if rep_atyp == 1:
                _recv_exact(sock, 6)
            elif rep_atyp == 4:
                _recv_exact(sock, 18)
            elif rep_atyp == 3:
                dlen = _recv_exact(sock, 1)[0]
                _recv_exact(sock, dlen + 2)
        finally:
            if was_nonblocking:
                sock.settimeout(0.0)

    def _maybe_target(sock, address):
        if sock.family not in (_socket.AF_INET, _socket.AF_INET6):
            return None
        if sock.type != _socket.SOCK_STREAM:
            return None
        if not isinstance(address, tuple) or len(address) < 2:
            return None
        raw_host, port = address[0], int(address[1])
        real_host = _resolve_synth(raw_host) or str(raw_host)
        if _is_bypassed(real_host):
            return None
        return real_host, port

    def _argusai_connect(self, address):
        target = _maybe_target(self, address)
        if target is None:
            return _orig_connect(self, address)
        _socks5_connect(self, target[0], target[1])

    def _argusai_connect_ex(self, address):
        target = _maybe_target(self, address)
        if target is None:
            return _orig_connect_ex(self, address)
        try:
            _socks5_connect(self, target[0], target[1])
            return 0
        except OSError as exc:
            return exc.errno or 111

    _socket.getaddrinfo = _argusai_getaddrinfo
    _socket.gethostbyname = _argusai_gethostbyname
    _socket.socket.connect = _argusai_connect
    _socket.socket.connect_ex = _argusai_connect_ex
    _socket.socket._argusai_proxy_hooked = True


try:
    _argusai_install_outbound_proxy_hook()
except Exception:
    pass
'''

# Node.js preload hook (loaded via NODE_OPTIONS="--require ...")
NODE_PROXY_PRELOAD_CJS = r'''
'use strict';
const net = require('net');
const http = require('http');
const https = require('https');

const proxyHost = (process.env.ARGUSAI_OUTBOUND_PROXY_HOST || '').trim();
const proxyPort = parseInt(process.env.ARGUSAI_OUTBOUND_PROXY_PORT || '', 10);

if (proxyHost && proxyPort > 0 && !global.__ARGUSAI_PROXY_HOOKED__) {
  global.__ARGUSAI_PROXY_HOOKED__ = true;
  const rawBypass = process.env.ARGUSAI_OUTBOUND_PROXY_BYPASS || '127.0.0.1,localhost,::1';
  const bypassRules = rawBypass.replace(/;/g, ',').split(',').map(s => s.trim().toLowerCase()).filter(Boolean);

  function isBypassed(host) {
    const clean = String(host || '').trim().replace(/^\[|\]$/g, '').toLowerCase().replace(/\.$/, '');
    if (!clean || clean === '127.0.0.1' || clean === 'localhost' || clean === '::1' || clean === proxyHost.toLowerCase()) {
      return true;
    }
    for (const rule of bypassRules) {
      if (rule === '*') return true;
      const r = rule.replace(/^\*/, '').replace(/^\[|\]$/g, '').replace(/\.$/, '');
      if (!r) continue;
      if (r.startsWith('.')) {
        if (clean === r.slice(1) || clean.endsWith(r)) return true;
      } else if (clean === r || clean.endsWith('.' + r)) {
        return true;
      }
    }
    return false;
  }

  // Patch http.globalAgent / https.globalAgent createConnection to tunnel via local HTTP CONNECT relay
  const origHttpsCreate = https.Agent.prototype.createConnection;
  https.Agent.prototype.createConnection = function argusaiHttpsCreate(options, callback) {
    const host = options.host || options.hostname || 'localhost';
    const port = Number(options.port || 443);
    if (options.path || isBypassed(host)) {
      return origHttpsCreate.call(this, options, callback);
    }
    const req = http.request({
      host: proxyHost,
      port: proxyPort,
      method: 'CONNECT',
      path: `${host}:${port}`,
      headers: { Host: `${host}:${port}` },
    });
    req.on('connect', (res, socket) => {
      if (res.statusCode !== 200) {
        socket.destroy();
        if (callback) callback(new Error(`Outbound proxy CONNECT failed: HTTP ${res.statusCode}`));
        return;
      }
      const tls = require('tls');
      const tlsSock = tls.connect({
        ...options,
        socket,
        servername: options.servername || (net.isIP(host) ? undefined : host),
      });
      if (callback) callback(null, tlsSock);
    });
    req.on('error', err => {
      if (callback) callback(err);
    });
    req.end();
    return undefined;
  };

  const origHttpCreate = http.Agent.prototype.createConnection;
  http.Agent.prototype.createConnection = function argusaiHttpCreate(options, callback) {
    const host = options.host || options.hostname || 'localhost';
    const port = Number(options.port || 80);
    if (options.path || isBypassed(host)) {
      return origHttpCreate.call(this, options, callback);
    }
    const req = http.request({
      host: proxyHost,
      port: proxyPort,
      method: 'CONNECT',
      path: `${host}:${port}`,
      headers: { Host: `${host}:${port}` },
    });
    req.on('connect', (res, socket) => {
      if (res.statusCode !== 200) {
        socket.destroy();
        if (callback) callback(new Error(`Outbound proxy CONNECT failed: HTTP ${res.statusCode}`));
        return;
      }
      if (callback) callback(null, socket);
    });
    req.on('error', err => {
      if (callback) callback(err);
    });
    req.end();
    return undefined;
  };
}
'''

# Pure-Python cross-platform shim helper invoked by .proxy-inject/bin/<tool>
SHIM_HELPER_PY = r'''#!/usr/bin/env python3
"""ArgusAI transparent outbound-proxy CLI shim helper."""
from __future__ import annotations

import ipaddress
import os
import select
import shutil
import socket
import struct
import subprocess
import sys
import time


def _proxy_addr():
    host = (os.environ.get("ARGUSAI_OUTBOUND_PROXY_HOST") or "127.0.0.1").strip()
    port = int(os.environ.get("ARGUSAI_OUTBOUND_PROXY_PORT") or "0")
    return host, port


def _find_real_binary(name: str) -> str | None:
    shim_dir = os.path.normcase(os.path.abspath(os.environ.get("ARGUSAI_PROXY_SHIM_DIR") or ""))
    path_parts = (os.environ.get("PATH") or "").split(os.pathsep)
    cleaned = [
        p for p in path_parts
        if p and os.path.normcase(os.path.abspath(p)) != shim_dir
    ]
    return shutil.which(name, path=os.pathsep.join(cleaned))


def _socks5_open(target_host: str, target_port: int, timeout: float = 15.0) -> socket.socket:
    phost, pport = _proxy_addr()
    if not pport:
        return socket.create_connection((target_host, target_port), timeout=timeout)
    sock = socket.create_connection((phost, pport), timeout=timeout)
    try:
        sock.sendall(b"\x05\x01\x00")
        resp = _recv_exact(sock, 2)
        if resp[0] != 5 or resp[1] != 0:
            raise OSError("SOCKS5 handshake rejected")
        ip_obj = None
        try:
            ip_obj = ipaddress.ip_address(target_host.strip("[]"))
        except ValueError:
            ip_obj = None
        if ip_obj is not None:
            atyp = 1 if ip_obj.version == 4 else 4
            addr_bytes = ip_obj.packed
        else:
            hb = target_host.encode("idna")
            atyp = 3
            addr_bytes = bytes([len(hb)]) + hb
        sock.sendall(b"\x05\x01\x00" + bytes([atyp]) + addr_bytes + struct.pack("!H", int(target_port)))
        rep = _recv_exact(sock, 4)
        if rep[0] != 5 or rep[1] != 0:
            raise OSError(f"SOCKS5 CONNECT failed (code={rep[1]})")
        if rep[3] == 1:
            _recv_exact(sock, 6)
        elif rep[3] == 4:
            _recv_exact(sock, 18)
        elif rep[3] == 3:
            dlen = _recv_exact(sock, 1)[0]
            _recv_exact(sock, dlen + 2)
        return sock
    except Exception:
        sock.close()
        raise


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("Unexpected EOF")
        buf.extend(chunk)
    return bytes(buf)


def _cmd_tunnel(host: str, port: int) -> int:
    sock = _socks5_open(host, port, timeout=20.0)
    sock.setblocking(False)
    stdin_fd = sys.stdin.buffer.fileno()
    stdout = sys.stdout.buffer
    try:
        while True:
            rlist, _, _ = select.select([sock, stdin_fd], [], [], 30.0)
            if sock in rlist:
                try:
                    data = sock.recv(65536)
                except BlockingIOError:
                    data = b""
                if not data:
                    break
                stdout.write(data)
                stdout.flush()
            if stdin_fd in rlist:
                data = os.read(stdin_fd, 65536)
                if not data:
                    try:
                        sock.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    break
                sock.sendall(data)
    finally:
        sock.close()
    return 0


def _dns_encode_name(name: str) -> bytes:
    out = bytearray()
    for label in name.strip(".").split("."):
        b = label.encode("idna")
        out.append(len(b))
        out.extend(b)
    out.append(0)
    return bytes(out)


def _dns_read_name(msg: bytes, offset: int) -> tuple[str, int]:
    labels = []
    jumped = False
    orig_offset = offset
    seen = 0
    while offset < len(msg) and seen < 128:
        seen += 1
        length = msg[offset]
        if length == 0:
            offset += 1
            break
        if (length & 0xC0) == 0xC0:
            if not jumped:
                orig_offset = offset + 2
                jumped = True
            ptr = ((length & 0x3F) << 8) | msg[offset + 1]
            offset = ptr
            continue
        offset += 1
        labels.append(msg[offset:offset + length].decode("utf-8", errors="replace"))
        offset += length
    return ".".join(labels), (orig_offset if jumped else offset)


_QTYPES = {"A": 1, "NS": 2, "CNAME": 5, "SOA": 6, "PTR": 12, "MX": 15, "TXT": 16, "AAAA": 28, "SRV": 33, "ANY": 255}
_QTYPE_NAMES = {v: k for k, v in _QTYPES.items()}


def _dns_tcp_query(domain: str, qtype_name: str = "A", server: str = "1.1.1.1") -> list[tuple[str, str, int, str]]:
    qtype = _QTYPES.get(qtype_name.upper(), 1)
    txid = os.urandom(2)
    header = txid + struct.pack("!HHHHH", 0x0100, 1, 0, 0, 0)
    question = _dns_encode_name(domain) + struct.pack("!HH", qtype, 1)
    payload = header + question
    sock = _socks5_open(server, 53, timeout=15.0)
    try:
        sock.sendall(struct.pack("!H", len(payload)) + payload)
        resp_len = struct.unpack("!H", _recv_exact(sock, 2))[0]
        msg = _recv_exact(sock, resp_len)
    finally:
        sock.close()
    if len(msg) < 12:
        return []
    qdcount, ancount = struct.unpack("!HH", msg[4:8])
    pos = 12
    for _ in range(qdcount):
        _, pos = _dns_read_name(msg, pos)
        pos += 4
    answers = []
    for _ in range(ancount):
        rname, pos = _dns_read_name(msg, pos)
        rtype, _rclass, ttl, rdlen = struct.unpack("!HHIH", msg[pos:pos + 10])
        pos += 10
        rdata = msg[pos:pos + rdlen]
        if rtype == 1 and rdlen == 4:
            val = socket.inet_ntop(socket.AF_INET, rdata)
        elif rtype == 28 and rdlen == 16:
            val = socket.inet_ntop(socket.AF_INET6, rdata)
        elif rtype in (2, 5, 12):
            val, _ = _dns_read_name(msg, pos)
        elif rtype == 15 and rdlen >= 2:
            pref = struct.unpack("!H", rdata[:2])[0]
            exch, _ = _dns_read_name(msg, pos + 2)
            val = f"{pref} {exch}"
        elif rtype == 16:
            parts = []
            i = 0
            while i < len(rdata):
                ln = rdata[i]
                i += 1
                parts.append(rdata[i:i + ln].decode("utf-8", errors="replace"))
                i += ln
            val = '"' + "".join(parts) + '"'
        else:
            val = rdata.hex()
        answers.append((rname, _QTYPE_NAMES.get(rtype, str(rtype)), ttl, val))
        pos += rdlen
    return answers


def _cmd_dig(args: list[str]) -> int:
    server = "1.1.1.1"
    qtype = "A"
    domain = ""
    short = False
    for arg in args:
        if arg.startswith("@") and len(arg) > 1:
            server = arg[1:]
        elif arg == "+short":
            short = True
        elif arg.startswith("+") or arg.startswith("-"):
            continue
        elif arg.upper() in _QTYPES and domain:
            qtype = arg.upper()
        elif not domain:
            domain = arg
    if not domain:
        sys.stderr.write("dig shim: target domain required\n")
        return 1
    try:
        rows = _dns_tcp_query(domain, qtype, server)
    except Exception as exc:
        sys.stderr.write(f"dig shim (via outbound proxy): {exc}\n")
        return 1
    for rname, rtype, ttl, val in rows:
        if short:
            print(val)
        else:
            print(f"{rname}.\t{ttl}\tIN\t{rtype}\t{val}")
    return 0


def _cmd_nslookup(args: list[str]) -> int:
    qtype = "A"
    domain = ""
    server = "1.1.1.1"
    for arg in args:
        if arg.lower().startswith("-type=") or arg.lower().startswith("-querytype="):
            qtype = arg.split("=", 1)[1].upper()
        elif arg.startswith("-"):
            continue
        elif not domain:
            domain = arg
        else:
            server = arg
    if not domain:
        sys.stderr.write("nslookup shim: target domain required\n")
        return 1
    try:
        rows = _dns_tcp_query(domain, qtype, server)
    except Exception as exc:
        sys.stderr.write(f"nslookup shim (via outbound proxy): {exc}\n")
        return 1
    print(f"Server:\t\t{server} (TCP via ArgusAI outbound proxy)")
    print(f"Name:\t{domain}")
    for _rname, rtype, _ttl, val in rows:
        print(f"{rtype}:\t{val}")
    return 0


def _cmd_whois(args: list[str]) -> int:
    server = "whois.iana.org"
    target = ""
    i = 0
    while i < len(args):
        if args[i] == "-h" and i + 1 < len(args):
            server = args[i + 1]
            i += 2
            continue
        if not args[i].startswith("-") and not target:
            target = args[i]
        i += 1
    if not target:
        sys.stderr.write("whois shim: target required\n")
        return 1

    def _query(srv: str, q: str) -> str:
        sock = _socks5_open(srv, 43, timeout=15.0)
        try:
            sock.sendall((q + "\r\n").encode("utf-8"))
            chunks = []
            while True:
                data = sock.recv(8192)
                if not data:
                    break
                chunks.append(data)
            return b"".join(chunks).decode("utf-8", errors="replace")
        finally:
            sock.close()

    try:
        out = _query(server, target)
        if server == "whois.iana.org":
            for line in out.splitlines():
                if line.lower().startswith("refer:"):
                    ref = line.split(":", 1)[1].strip()
                    if ref:
                        out = _query(ref, target)
                    break
        sys.stdout.write(out)
        return 0
    except Exception as exc:
        sys.stderr.write(f"whois shim (via outbound proxy): {exc}\n")
        return 1


def _cmd_ping(args: list[str]) -> int:
    count = 4
    target = ""
    i = 0
    while i < len(args):
        if args[i] in ("-c", "-n") and i + 1 < len(args):
            try:
                count = max(1, min(10, int(args[i + 1])))
            except ValueError:
                pass
            i += 2
            continue
        if not args[i].startswith("-") and not target:
            target = args[i]
        i += 1
    if not target:
        sys.stderr.write("ping shim: target host required\n")
        return 1
    print(f"[argusai outbound-proxy] ICMP cannot traverse HTTP/SOCKS proxy; measuring proxied TCP RTT to {target}:")
    ok_count = 0
    for seq in range(1, count + 1):
        started = time.perf_counter()
        connected_port = None
        last_err = ""
        for port in (443, 80):
            try:
                sock = _socks5_open(target, port, timeout=8.0)
                sock.close()
                connected_port = port
                break
            except Exception as exc:
                last_err = str(exc)
        ms = (time.perf_counter() - started) * 1000.0
        if connected_port is not None:
            ok_count += 1
            print(f"seq={seq} tcp/{connected_port} via proxy: time={ms:.1f} ms")
        else:
            print(f"seq={seq} failed via proxy: {last_err}")
    print(f"--- {target} proxied TCP ping statistics: {count} probes, {ok_count} succeeded ---")
    return 0 if ok_count else 1


def _exec_real(name: str, extra_prefix: list[str], args: list[str]) -> int:
    real = _find_real_binary(name)
    if not real:
        sys.stderr.write(f"{name}: command not found\n")
        return 127
    proc = subprocess.run([real, *extra_prefix, *args])
    return int(proc.returncode)


def main() -> int:
    if len(sys.argv) < 2:
        return 2
    cmd = sys.argv[1]
    rest = sys.argv[2:]
    if cmd == "--tunnel" and len(rest) >= 2:
        return _cmd_tunnel(rest[0], int(rest[1]))
    phost, pport = _proxy_addr()
    http_proxy = f"http://{phost}:{pport}" if pport else ""
    if cmd == "dig":
        return _cmd_dig(rest)
    if cmd == "nslookup":
        return _cmd_nslookup(rest)
    if cmd == "whois":
        return _cmd_whois(rest)
    if cmd == "ping":
        return _cmd_ping(rest)
    if cmd == "curl":
        has_proxy = any(a in ("-x", "--proxy", "--noproxy") or a.startswith("--proxy=") for a in rest)
        prefix = ["--proxy", http_proxy] if (http_proxy and not has_proxy) else []
        return _exec_real("curl", prefix, rest)
    if cmd == "nmap":
        has_proxies = any(a == "--proxies" or a.startswith("--proxies=") for a in rest)
        prefix = ["-sT", "-Pn", "--proxies", http_proxy] if (http_proxy and not has_proxies) else []
        return _exec_real("nmap", prefix, rest)
    if cmd in ("ssh", "scp"):
        has_pc = any("proxycommand" in a.lower() for a in rest)
        if pport and not has_pc:
            helper = os.path.abspath(__file__)
            py = sys.executable
            pc = f'"{py}" "{helper}" --tunnel %h %p'
            prefix = ["-o", f"ProxyCommand={pc}"]
        else:
            prefix = []
        return _exec_real(cmd, prefix, rest)
    if cmd in ("nc", "ncat"):
        has_x = any(a in ("-x", "--proxy") for a in rest)
        if pport and not has_x:
            prefix = ["-x", f"{phost}:{pport}", "-X", "5"] if cmd == "nc" else ["--proxy", f"{phost}:{pport}", "--proxy-type", "socks5"]
        else:
            prefix = []
        return _exec_real(cmd, prefix, rest)
    return _exec_real(cmd, [], rest)


if __name__ == "__main__":
    raise SystemExit(main())
'''

_SHIMMED_COMMANDS = ("curl", "ssh", "scp", "nmap", "nc", "ncat", "dig", "nslookup", "whois", "ping")


def resolve_shim_python_executable(sandbox_root: Path | None = None) -> str:
    """Pick a real Python executable usable by CLI shims (avoiding frozen binaries)."""
    is_win = platform.system().lower().startswith("win")
    if sandbox_root is not None:
        venv_py = (
            Path(sandbox_root) / ".venv" / ("Scripts" if is_win else "bin") / ("python.exe" if is_win else "python")
        )
        if venv_py.is_file():
            return str(venv_py)
    from argusai.core.infra.runtime_exec import frozen_self_executable, is_frozen_runtime

    frozen = is_frozen_runtime()
    if not frozen and sys.executable:
        return sys.executable
    frozen_paths: set[Path] = set()
    if frozen:
        for raw in (sys.executable, frozen_self_executable()):
            if raw:
                try:
                    frozen_paths.add(Path(raw).resolve())
                except OSError:
                    pass
    for name in ("python3", "python"):
        candidate = shutil.which(name)
        if not candidate:
            continue
        try:
            if Path(candidate).resolve() in frozen_paths:
                continue
        except OSError:
            pass
        return candidate
    return ""


def _ensure_proxy_inject_bundle(base_dir: Path, python_exe: str, relay_host: str, relay_port: int, bypass_csv: str) -> dict[str, Path]:
    """Write/update the Node preload hook, curlrc, and optional PATH shims under ``base_dir/.proxy-inject``."""
    inject_root = Path(base_dir) / PROXY_INJECT_DIRNAME
    bin_dir = inject_root / "bin"
    curl_home = inject_root / "curl_home"
    inject_root.mkdir(parents=True, exist_ok=True)
    curl_home.mkdir(parents=True, exist_ok=True)

    node_hook = inject_root / "node_proxy_hook.cjs"
    if not node_hook.exists() or node_hook.read_text(encoding="utf-8", errors="replace") != NODE_PROXY_PRELOAD_CJS:
        node_hook.write_text(NODE_PROXY_PRELOAD_CJS, encoding="utf-8", newline="\n")

    curlrc_content = f"proxy = http://{relay_host}:{relay_port}\nnoproxy = {bypass_csv}\n"
    curlrc = curl_home / ".curlrc"
    if not curlrc.exists() or curlrc.read_text(encoding="utf-8", errors="replace") != curlrc_content:
        curlrc.write_text(curlrc_content, encoding="utf-8", newline="\n")

    shim_py = inject_root / "argusai_proxy_shim.py"
    if python_exe:
        bin_dir.mkdir(parents=True, exist_ok=True)
        if not shim_py.exists() or shim_py.read_text(encoding="utf-8", errors="replace") != SHIM_HELPER_PY:
            shim_py.write_text(SHIM_HELPER_PY, encoding="utf-8", newline="\n")
            try:
                shim_py.chmod(0o755)
            except OSError:
                pass

        is_win = platform.system().lower().startswith("win")
        for cmd in _SHIMMED_COMMANDS:
            if is_win:
                wrapper = bin_dir / f"{cmd}.cmd"
                body = f'@echo off\r\n"{python_exe}" "{shim_py}" {cmd} %*\r\n'
                if not wrapper.exists() or wrapper.read_text(encoding="utf-8", errors="replace") != body:
                    wrapper.write_text(body, encoding="utf-8", newline="")
            else:
                wrapper = bin_dir / cmd
                body = f'#!/bin/sh\nexec "{python_exe}" "{shim_py}" {cmd} "$@"\n'
                if not wrapper.exists() or wrapper.read_text(encoding="utf-8", errors="replace") != body:
                    wrapper.write_text(body, encoding="utf-8", newline="\n")
                    try:
                        wrapper.chmod(0o755)
                    except OSError:
                        pass

    return {
        "root": inject_root,
        "bin": bin_dir,
        "node_hook": node_hook,
        "shim_py": shim_py,
        "curl_home": curl_home,
    }


def apply_shell_proxy_injection(
    env: dict[str, str] | None,
    *,
    sandbox_root: Path | None = None,
    python_executable: str = "",
    cfg: OutboundProxyConfig | None = None,
    override_proxy: str | None = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    """Inject default transparent proxy settings into a child process ``env`` dict.

    Returns ``(new_env, metadata)``. If no target outbound proxy is active (or
    ``apply_to_shell`` is disabled), returns a clean copy of ``env`` unchanged.
    """
    effective = cfg or get_runtime_outbound_config()
    out_env = dict(os.environ if env is None else env)
    if not effective.apply_to_shell and not override_proxy:
        return out_env, {"injected": False}

    relay = get_target_proxy_relay(override_proxy=override_proxy, cfg=effective)
    if relay is None or not relay.port:
        return out_env, {"injected": False}

    bypass_list = get_shell_bypass_list(effective)
    bypass_csv = ",".join(bypass_list)
    http_url = relay.http_url
    socks_url = relay.socks5h_url

    # 1. Standard proxy env vars (both uppercase and lowercase for Go/Rust/Python/curl/wget/npm/pip)
    out_env["HTTP_PROXY"] = http_url
    out_env["HTTPS_PROXY"] = http_url
    out_env["http_proxy"] = http_url
    out_env["https_proxy"] = http_url
    out_env["ALL_PROXY"] = socks_url
    out_env["all_proxy"] = socks_url
    out_env["NO_PROXY"] = bypass_csv
    out_env["no_proxy"] = bypass_csv

    # 2. Internal hook coordinates for Python sitecustomize + Node preload + CLI shims
    out_env["ARGUSAI_OUTBOUND_PROXY_HOST"] = relay.host
    out_env["ARGUSAI_OUTBOUND_PROXY_PORT"] = str(relay.port)
    out_env["ARGUSAI_OUTBOUND_PROXY_BYPASS"] = bypass_csv
    out_env["ARGUSAI_OUTBOUND_PROXY_DNS"] = "1" if effective.proxy_dns else "0"

    # 3. Node.js native fetch proxy env + JVM SOCKS/HTTP proxy
    out_env["NODE_USE_ENV_PROXY"] = "1"
    java_opts = (
        f"-DsocksProxyHost={relay.host} -DsocksProxyPort={relay.port} "
        f"-Dhttp.proxyHost={relay.host} -Dhttp.proxyPort={relay.port} "
        f"-Dhttps.proxyHost={relay.host} -Dhttps.proxyPort={relay.port}"
    )
    existing_java = str(out_env.get("JAVA_TOOL_OPTIONS") or "").strip()
    if "-DsocksProxyHost=" not in existing_java:
        out_env["JAVA_TOOL_OPTIONS"] = f"{existing_java} {java_opts}".strip()

    # 4. Materialize bundle (Node hook, curlrc, PATH shims) when we have a writable workspace
    meta: dict[str, Any] = {
        "injected": True,
        "relay_host": relay.host,
        "relay_port": relay.port,
        "strict_sandbox_net": bool(effective.strict_sandbox_net),
    }
    if sandbox_root is not None:
        root_path = Path(sandbox_root)
        py_exe = str(python_executable or "").strip() or resolve_shim_python_executable(root_path)
        try:
            if not py_exe:
                log.warning(
                    "No non-frozen Python interpreter found; skipping shell proxy CLI shims (keeping env vars and NODE_OPTIONS)"
                )
            paths = _ensure_proxy_inject_bundle(root_path, py_exe, relay.host, relay.port, bypass_csv)
            out_env["CURL_HOME"] = str(paths["curl_home"])
            # Append Node preload --require (use POSIX slashes on Windows so quotes don't parse backslashes as escapes)
            is_win = os.name == "nt" or platform.system().lower().startswith("win")
            node_hook_str = paths["node_hook"].as_posix() if is_win else str(paths["node_hook"])
            req_flag = f'--require "{node_hook_str}"' if " " in node_hook_str else f"--require {node_hook_str}"
            existing_node = str(out_env.get("NODE_OPTIONS") or "").strip()
            if "node_proxy_hook.cjs" not in existing_node:
                out_env["NODE_OPTIONS"] = f"{existing_node} {req_flag}".strip()
            meta["node_hook"] = str(paths["node_hook"])
            if py_exe:
                out_env["ARGUSAI_PROXY_SHIM_DIR"] = str(paths["bin"])
                # Prepend .proxy-inject/bin to PATH (deduplicated)
                existing_path = out_env.get("PATH", "")
                bin_str = str(paths["bin"])
                if bin_str not in existing_path.split(os.pathsep):
                    out_env["PATH"] = bin_str + (os.pathsep + existing_path if existing_path else "")
                # Git SSH over proxy tunnel (balanced outer + escaped inner quotes for sh -c)
                shim_py = paths["shim_py"]
                py_ssh = Path(py_exe).as_posix() if is_win else py_exe
                shim_ssh = shim_py.as_posix() if is_win else str(shim_py)
                out_env.setdefault("GIT_SSH_COMMAND", f'ssh -o ProxyCommand="\\"{py_ssh}\\" \\"{shim_ssh}\\" --tunnel %h %p"')
                meta["shim_dir"] = bin_str
        except Exception as exc:
            log.warning("Failed to prepare shell proxy injection bundle: %s", exc)
    return out_env, meta


def wrap_argv_with_strict_net_sandbox(argv: list[str], meta: dict[str, Any]) -> list[str]:
    """Optionally wrap argv in macOS ``sandbox-exec`` to block direct external network sockets.

    Only activated when ``strict_sandbox_net=True`` on macOS and ``sandbox-exec`` is
    available. Allows outbound connections exclusively to loopback/relay port and
    local Unix domain sockets, denying all direct external TCP/UDP/ICMP packets at
    the XNU kernel level.
    """
    if not meta.get("injected") or not meta.get("strict_sandbox_net"):
        return argv
    if platform.system().lower() != "darwin":
        return argv
    sandbox_exec = shutil.which("sandbox-exec")
    if not sandbox_exec:
        return argv
    relay_port = int(meta.get("relay_port") or 0)
    if relay_port <= 0:
        return argv
    profile = (
        "(version 1)\n"
        "(allow default)\n"
        "(deny network-outbound)\n"
        "(allow network-outbound (remote unix-socket))\n"
        f'(allow network-outbound (remote ip "localhost:{relay_port}"))\n'
        '(allow network-outbound (remote ip "localhost:*"))\n'
    )
    return [sandbox_exec, "-p", profile, *argv]

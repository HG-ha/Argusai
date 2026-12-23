"""Tests for shared certifi-backed TLS context helper and call-site wiring."""

from __future__ import annotations

import io
import json
import ssl
from pathlib import Path
from unittest.mock import patch

import certifi

from argusai.core.infra import mcp_registry, skill_registry
from argusai.core.infra.tls import create_tls_context


def test_create_tls_context_loads_certifi_and_env_ca(tmp_path: Path, monkeypatch) -> None:
    loaded: list[str] = []

    class FakeContext:
        def load_verify_locations(self, *, cafile: str | None = None) -> None:
            assert cafile is not None
            loaded.append(cafile)

    fake_env_ca = tmp_path / "corp.pem"
    fake_env_ca.write_text("dummy", encoding="utf-8")
    monkeypatch.setenv("SSL_CERT_FILE", str(fake_env_ca))
    monkeypatch.setattr(ssl, "create_default_context", lambda: FakeContext())

    ctx = create_tls_context()
    assert isinstance(ctx, FakeContext)
    assert str(fake_env_ca) in loaded
    assert certifi.where() in loaded


def test_create_tls_context_produces_nonempty_ca_store_from_empty_default(monkeypatch) -> None:
    # Simulate a frozen macOS OpenSSL build whose default verify paths are empty.
    empty_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    assert empty_ctx.cert_store_stats()["x509_ca"] == 0
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setattr(ssl, "create_default_context", lambda: empty_ctx)

    ctx = create_tls_context()
    assert ctx.cert_store_stats()["x509_ca"] > 50


def test_skill_and_mcp_registry_pass_ssl_context_to_urlopen(monkeypatch) -> None:
    seen_contexts: list[object] = []

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=0, context=None):
        seen_contexts.append(context)
        return FakeResp(json.dumps({"skills": []}).encode("utf-8"))

    monkeypatch.setattr(skill_registry, "urlopen", fake_urlopen)
    monkeypatch.setattr(mcp_registry, "urlopen", fake_urlopen)

    skill_registry._read_url_bytes("https://skills.sh/api/search?q=security", max_bytes=1024)
    mcp_registry._request_json("https://registry.modelcontextprotocol.io/v0/servers?limit=1")

    assert len(seen_contexts) == 2
    assert all(isinstance(ctx, ssl.SSLContext) for ctx in seen_contexts)
    assert all(ctx.cert_store_stats()["x509_ca"] > 50 for ctx in seen_contexts)


def test_no_unwrapped_external_urlopen_or_default_context_calls() -> None:
    root = Path("argusai")
    allowed_urlopen = {
        Path("argusai/core/infra/skill_registry.py"),
        Path("argusai/core/infra/mcp_registry.py"),
        Path("argusai/core/security/mcp_provision.py"),
        Path("argusai/core/reverse/toolchain_install.py"),
        Path("argusai/core/security/weak_credentials.py"),
        Path("argusai/core/managed_runtimes.py"),
        Path("argusai/gui/files.py"),
        # Localhost HTTP only:
        Path("argusai/core/browser/browser_attach.py"),
        Path("argusai/core/agent_runtimes/mcp_proxy.py"),
        Path("argusai/cli/commands/proxy.py"),
    }
    allowed_default_ctx = {
        Path("argusai/core/infra/tls.py"),
        Path("argusai/core/managed_runtimes.py"),
        # Intentionally unverified (CERT_NONE):
        Path("argusai/core/security/proxy_server.py"),
        Path("argusai/core/security/network_recon.py"),
    }
    for path in root.rglob("*.py"):
        if "vendor" in path.parts or "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if "urlopen(" in text and path not in allowed_urlopen:
            raise AssertionError(f"Unreviewed urlopen() in {path}; pass context=create_tls_context()")
        if "ssl.create_default_context()" in text and path not in allowed_default_ctx:
            raise AssertionError(f"Bare ssl.create_default_context() in {path}; use create_tls_context()")

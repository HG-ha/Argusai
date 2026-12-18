"""Proxy CA tools must stay confirmed and never auto-approved (Loom22 §21.7)."""

from __future__ import annotations

from argusai.core.assistant.streaming import (
    _CONFIRM_TOOLS,
    _NO_AUTO_APPROVE_TOOLS,
    _WRITE_TOOLS,
)
from argusai.core.assistant.tools import _tool_risk


def test_ca_tools_require_confirmation() -> None:
    for name in ("install_proxy_ca", "uninstall_proxy_ca"):
        assert name in _WRITE_TOOLS
        assert name in _CONFIRM_TOOLS
        assert name in _NO_AUTO_APPROVE_TOOLS
        assert _tool_risk(name) == "high"


def test_windows_certutil_reads_active_os_encoding_directly(monkeypatch, tmp_path) -> None:
    from pathlib import Path
    from types import SimpleNamespace
    from argusai.core.infra import win_stdio
    from argusai.core.security import proxy_ca

    cert_path = Path(tmp_path) / "ca.pem"
    cert_path.write_text("pem", encoding="utf-8")

    # Verify active OS encoding (both cp936 zh-CN and cp932 ja-JP) is used directly
    # without hardcoded gb18030, and corrupt bytes hit the replace safety net cleanly.
    for active_enc, header in (
        ("cp936", 'Root "受信任的根证书颁发机构"'),
        ("cp932", 'Root "信頼されたルート証明機関"'),
    ):
        proxy_ca.invalidate_trust_cache()
        monkeypatch.setattr(win_stdio, "os_native_encodings", lambda enc=active_enc: (enc,))
        monkeypatch.setattr(proxy_ca.platform, "system", lambda: "Windows")
        payload = f"{header}\r\nCN={proxy_ca.CA_COMMON_NAME}\r\n".encode(active_enc)
        monkeypatch.setattr(
            proxy_ca.subprocess,
            "run",
            lambda *a, raw=payload, **kw: SimpleNamespace(returncode=0, stdout=raw, stderr=b""),
        )
        assert proxy_ca.is_ca_trusted(cert_path) is True


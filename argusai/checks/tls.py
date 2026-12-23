"""TLS / certificate inspection."""

from __future__ import annotations

import asyncio
import ssl
from datetime import datetime, timezone
from typing import AsyncIterator
from urllib.parse import urlparse

from argusai.core.check import Check, register
from argusai.core.context import Context
from argusai.core.finding import Finding, Severity
from argusai.core.target import Target


@register
class TLSCheck(Check):
    id = "tls"
    name = "TLS & certificate"
    description = "Inspect TLS version, cert expiry, key type."
    order = 30

    async def run(
        self, target: Target, ctx: Context
    ) -> AsyncIterator[Finding]:
        u = urlparse(target.url)
        if u.scheme != "https":
            yield Finding(
                id="tls.plaintext",
                category="tls",
                severity=Severity.HIGH,
                title="Target served over plaintext HTTP",
                url=target.url,
                description=(
                    "The target is accessed over HTTP; all traffic including credentials "
                    "and tokens can be intercepted or modified in transit."
                ),
                remediation="Serve the site over HTTPS and 301 redirect all HTTP traffic.",
                cwe="CWE-319",
            )
            return

        host = u.hostname or ""
        port = u.port or 443
        try:
            info = await asyncio.to_thread(_probe_tls, host, port)
        except Exception as e:
            yield Finding(
                id="tls.probe-failed",
                category="tls",
                severity=Severity.INFO,
                title=f"TLS probe failed for {host}:{port}",
                url=target.url,
                description=str(e),
            )
            return

        now = datetime.now(tz=timezone.utc)
        not_after = info["not_after"]
        days_left = (not_after - now).days
        # Replace datetimes with iso strings so evidence is JSON-serialisable.
        info["not_after"] = not_after.isoformat()
        info["not_before"] = info["not_before"].isoformat()
        info["days_left"] = days_left
        if days_left < 0:
            sev = Severity.CRITICAL
            title = f"TLS certificate expired ({-days_left} days ago)"
        elif days_left < 14:
            sev = Severity.HIGH
            title = f"TLS certificate expires soon ({days_left} days)"
        elif days_left < 30:
            sev = Severity.MEDIUM
            title = f"TLS certificate expires in {days_left} days"
        else:
            sev = None
            title = ""
        if sev:
            yield Finding(
                id="tls.cert-expiry",
                category="tls",
                severity=sev,
                title=title,
                url=target.url,
                description="Certificate expiry window is approaching or already past.",
                evidence=info,
                remediation="Renew the certificate. Configure automated renewal (ACME).",
                cwe="CWE-295",
            )

        proto = info.get("protocol", "")
        if proto in ("TLSv1", "TLSv1.1", "SSLv3"):
            yield Finding(
                id="tls.weak-protocol",
                category="tls",
                severity=Severity.HIGH,
                title=f"Legacy TLS version negotiated: {proto}",
                url=target.url,
                description="Legacy TLS versions have known weaknesses and must be disabled.",
                evidence=info,
                remediation="Disable TLS < 1.2 at the edge (nginx/openresty/cloud LB).",
                cwe="CWE-326",
            )

        cipher_name = str(info.get("cipher") or "")
        cipher_bits = int(info.get("cipher_bits") or 0)
        if _is_weak_cipher(cipher_name, cipher_bits):
            yield Finding(
                id="tls.weak-cipher",
                category="tls",
                severity=Severity.HIGH,
                title=f"Weak TLS cipher negotiated: {cipher_name or f'{cipher_bits}-bit'}",
                url=target.url,
                description="The negotiated cipher suite uses weak or deprecated cryptography.",
                evidence=info,
                remediation="Restrict server cipher suites to strong AEAD ciphers (AES-GCM / ChaCha20-Poly1305).",
                cwe="CWE-327",
            )

        # Informational finding with the full handshake details.
        yield Finding(
            id="tls.info",
            category="tls",
            severity=Severity.INFO,
            title="TLS handshake details",
            url=target.url,
            evidence=info,
        )


def _is_weak_cipher(cipher_name: str, cipher_bits: int) -> bool:
    upper = (cipher_name or "").upper()
    if any(token in upper for token in ("RC4", "3DES", "DES", "NULL", "EXPORT", "MD5", "ANON")):
        return True
    return 0 < cipher_bits < 128


def _parse_der_cert(cert_der: bytes) -> dict:
    from cryptography import x509

    cert = x509.load_der_x509_certificate(cert_der)
    not_before = getattr(cert, "not_valid_before_utc", None) or cert.not_valid_before.replace(tzinfo=timezone.utc)
    not_after = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(tzinfo=timezone.utc)
    san: list[str] = []
    try:
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        san = list(ext.value.get_values_for_type(x509.DNSName))
    except x509.ExtensionNotFound:
        san = []
    return {
        "subject": cert.subject.rfc4514_string(),
        "issuer": cert.issuer.rfc4514_string(),
        "not_before": not_before,
        "not_after": not_after,
        "san": san,
        "serial": format(cert.serial_number, "X"),
    }


def _extract_handshake_info(ssock: ssl.SSLSocket, *, verified: bool, verify_error: str = "") -> dict:
    cipher = ssock.cipher()
    cert_der = ssock.getpeercert(binary_form=True)
    if cert_der:
        cert_info = _parse_der_cert(cert_der)
    else:
        cert = ssock.getpeercert() or {}
        cert_info = {
            "subject": _flat_dn(cert.get("subject", ())),
            "issuer": _flat_dn(cert.get("issuer", ())),
            "not_before": _parse_cert_time(cert.get("notBefore", "")),
            "not_after": _parse_cert_time(cert.get("notAfter", "")),
            "san": [v for k, v in cert.get("subjectAltName", []) if k == "DNS"],
            "serial": cert.get("serialNumber", ""),
        }
    info = {
        "protocol": ssock.version() or "",
        "cipher": cipher[0] if cipher else "",
        "cipher_bits": cipher[2] if cipher else 0,
        "verified": verified,
        **cert_info,
    }
    if verify_error:
        info["verify_error"] = verify_error
    return info


def _probe_tls(host: str, port: int) -> dict:
    from argusai.core.infra.outbound_proxy import create_proxied_socket
    from argusai.core.infra.tls import create_tls_context

    ctx = create_tls_context()
    try:
        with create_proxied_socket(host, port, timeout=10) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                return _extract_handshake_info(ssock, verified=True)
    except ssl.SSLCertVerificationError as exc:
        unverified_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        unverified_ctx.check_hostname = False
        unverified_ctx.verify_mode = ssl.CERT_NONE
        try:
            unverified_ctx.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
        except (AttributeError, ValueError):
            pass
        with create_proxied_socket(host, port, timeout=10) as sock:
            with unverified_ctx.wrap_socket(sock, server_hostname=host) as ssock:
                return _extract_handshake_info(ssock, verified=False, verify_error=str(exc))


def _flat_dn(dn) -> str:
    parts = []
    for rdn in dn:
        for k, v in rdn:
            parts.append(f"{k}={v}")
    return ",".join(parts)


def _parse_cert_time(s: str):
    if not s:
        return datetime.min.replace(tzinfo=timezone.utc)
    return datetime.strptime(s, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)

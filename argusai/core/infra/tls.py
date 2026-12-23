"""Shared TLS trust helper for outbound stdlib HTTPS/WSS connections.

Frozen macOS builds (Nuitka) can point OpenSSL at build-machine CA paths that
do not exist on a user's Mac, causing ``CERTIFICATE_VERIFY_FAILED: unable to
get local issuer certificate`` on ``urllib.request.urlopen`` and bare
``ssl.create_default_context()`` calls while ``httpx`` keeps working through
``certifi``. This helper keeps system/operator trust and adds ``certifi``'s
Mozilla bundle (plus ``SSL_CERT_FILE`` when it points to an existing file).
"""

from __future__ import annotations

import logging
import os
import ssl

log = logging.getLogger("argusai.tls")


def create_tls_context() -> ssl.SSLContext:
    """Return a verifying SSLContext that works in frozen macOS builds."""
    context = ssl.create_default_context()
    env_ca = str(os.environ.get("SSL_CERT_FILE") or "").strip()
    if env_ca and os.path.isfile(env_ca):
        try:
            context.load_verify_locations(cafile=env_ca)
        except Exception:
            log.debug("failed to load SSL_CERT_FILE=%s", env_ca, exc_info=True)
    try:
        import certifi

        cafile = certifi.where()
        if cafile and os.path.isfile(cafile):
            context.load_verify_locations(cafile=cafile)
    except Exception:
        log.debug("certifi CA bundle unavailable; using default SSL context", exc_info=True)
    return context


__all__ = ["create_tls_context"]

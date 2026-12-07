"""Centralized ``httpx.AsyncClient`` factories for ArgusAI.

Three explicit traffic planes:

- :func:`direct_async_client` — strictly direct (``trust_env=False``) for local
  loopback / internal IPC calls that must never leave the host.
- :func:`ai_async_client` — LLM API traffic honoring per-endpoint override,
  global ``AIProxyConfig``, and MITM-safe OS system proxy resolution.
- :func:`target_async_client` — target-facing scan / tool / MITM-upstream
  traffic honoring ``OutboundProxyConfig`` (plus optional per-task override).
"""

from __future__ import annotations

from typing import Any

import httpx


def direct_async_client(**kwargs: Any) -> httpx.AsyncClient:
    """``httpx.AsyncClient`` with ``trust_env=False`` (strictly direct)."""
    kwargs.pop("trust_env", None)
    return httpx.AsyncClient(trust_env=False, **kwargs)


def ai_async_client(endpoint: Any = None, **kwargs: Any) -> httpx.AsyncClient:
    """``httpx.AsyncClient`` routed via the AI proxy plane (MITM-loop safe)."""
    from argusai.core.infra.outbound_proxy import get_ai_proxy_http_url

    kwargs.pop("trust_env", None)
    if "proxy" not in kwargs and "mounts" not in kwargs:
        proxy_url = get_ai_proxy_http_url(endpoint=endpoint)
        if proxy_url:
            kwargs["proxy"] = proxy_url
    return direct_async_client(**kwargs)


def target_async_client(
    *,
    proxy_override: str | None = None,
    **kwargs: Any,
) -> httpx.AsyncClient:
    """``httpx.AsyncClient`` routed via the target outbound proxy plane."""
    from argusai.core.infra.outbound_proxy import get_target_proxy_http_url

    kwargs.pop("trust_env", None)
    if "proxy" not in kwargs and "mounts" not in kwargs:
        proxy_url = get_target_proxy_http_url(override_proxy=proxy_override)
        if proxy_url:
            kwargs["proxy"] = proxy_url
    return direct_async_client(**kwargs)

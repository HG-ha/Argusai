"""Scoped URL/host matching in command.in_scope."""

from __future__ import annotations

from argusai.core.infra.command import host_from_target, in_scope, normalize_scope


def test_in_scope_strips_scheme_port_and_path_from_scope_items() -> None:
    assert in_scope("http://127.0.0.1:8899/api/login", ["127.0.0.1:8899"]) is True
    assert in_scope("http://127.0.0.1:9000/other", ["http://127.0.0.1:8899/"]) is True
    assert in_scope("http://127.0.0.2:8899/api", ["127.0.0.1:8899"]) is False


def test_in_scope_handles_wildcard_subdomains_and_allow_all() -> None:
    assert in_scope("https://any.host.invalid:1234/x", ["*"]) is True
    assert in_scope("https://api.example.com/v1", ["*.example.com"]) is True
    assert in_scope("https://example.com/", ["https://*.example.com:8443/path"]) is True
    assert in_scope("https://evil-example.com/", ["*.example.com"]) is False


def test_in_scope_ipv6_and_normalize_scope() -> None:
    assert host_from_target("::1") == "::1"
    assert host_from_target("http://[::1]:8080/x") == "::1"
    assert in_scope("http://[::1]:8080/test", ["[::1]:8080"]) is True
    assert normalize_scope("127.0.0.1:8899, *.example.com") == ["127.0.0.1:8899", "*.example.com"]

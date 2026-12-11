"""``/autoapprove`` bridge: the full auto-approve mode from CLI and channels."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from argusai.core.assistant.session import AssistantSession
from argusai.core.assistant.tools import ToolRegistry
from argusai.gui.assistant_tools import AssistantToolsMixin
from argusai.gui.channels import ChannelsMixin

ORDINARY = "http_probe"  # confirmable, not high-risk
HIGH_RISK = "sqli_probe_param"  # confirmable, never auto-approved by default


def _host(tmp_path) -> tuple[ChannelsMixin, AssistantSession]:
    registry = ToolRegistry()
    for name in (ORDINARY, HIGH_RISK):
        registry.register(name, "probe", {}, lambda: {})
    session = AssistantSession(registry=registry)
    settings = SimpleNamespace(assistant_auto_approve=False, assistant_tool_always_allow=[])

    class Host(AssistantToolsMixin, ChannelsMixin):
        settings_mgr = SimpleNamespace(
            get=lambda: settings,
            update=lambda fn: pytest.fail("global setting changed"),
        )
        _assistant_sessions = {"s1": session}

        def _validate_session_id(self, value):
            return value

        def _ensure_session(self, value):
            return self._assistant_sessions[value]

        def _session_path(self, value):
            return tmp_path / f"{value}.json"

        def _sync_child_auto_allow(self, _session):
            return {}

        def _save_session(self, _path, _session, _name):
            return None

        def get_assistant_session(self, session_id):
            current = self._assistant_sessions[session_id]
            return {"ok": True, "auto_approve_mode": current.user_auto_approve_mode}

    return Host(), session


def test_on_off_and_status_follow_the_session_mode(tmp_path) -> None:
    host, session = _host(tmp_path)

    assert host._channel_session_option("s1", "autoapprove", "status") == {
        "ok": True,
        "enabled": False,
    }
    turned_on = host._channel_session_option("s1", "autoapprove", "on")
    assert turned_on["ok"] and turned_on["enabled"] is True
    assert session.user_auto_approve_mode
    # Same effect as the desktop composer toggle: every confirmable tool,
    # high-risk included, runs unasked.
    assert session._tool_auto_approved(HIGH_RISK, {})
    assert host._channel_session_option("s1", "autoapprove", "status")["enabled"] is True

    turned_off = host._channel_session_option("s1", "autoapprove", "off")
    assert turned_off["ok"] and turned_off["enabled"] is False
    assert not session.user_auto_approve_mode
    assert not session._tool_auto_approved(HIGH_RISK, {})


def test_rejects_unknown_actions(tmp_path) -> None:
    host, session = _host(tmp_path)
    result = host._channel_session_option("s1", "autoapprove", "maybe")
    assert result["ok"] is False
    assert not session.user_auto_approve_mode


def test_allow_off_is_a_real_kill_switch_for_full_mode(tmp_path) -> None:
    host, session = _host(tmp_path)
    host._channel_session_option("s1", "autoapprove", "on")

    result = host._channel_session_option("s1", "tools", "disable_all")

    assert result["ok"]
    assert not session.user_auto_approve_mode
    assert not session._tool_auto_approved(ORDINARY, {})
    assert session.auto_approve_tools() == []


def test_ordinary_only_narrows_full_mode_and_keeps_its_own_grant(tmp_path) -> None:
    host, session = _host(tmp_path)
    host._channel_session_option("s1", "autoapprove", "on")

    result = host._channel_session_option("s1", "tools", "allow_standard")

    assert result["ok"]
    assert not session.user_auto_approve_mode
    # Leaving the mode clears the allow-list, so the ordinary grant is applied
    # afterwards — not wiped by it.
    assert session._tool_auto_approved(ORDINARY, {})
    assert not session._tool_auto_approved(HIGH_RISK, {})


def test_allow_all_keeps_full_mode_untouched(tmp_path) -> None:
    host, session = _host(tmp_path)
    host._channel_session_option("s1", "autoapprove", "on")

    result = host._channel_session_option("s1", "tools", "allow_all")

    assert result["ok"]
    assert session.user_auto_approve_mode
    assert session._tool_auto_approved(HIGH_RISK, {})

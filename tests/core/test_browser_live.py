"""Live-browser hand-off state machine + CDP input payload builders."""

from __future__ import annotations

import time

import pytest

from argusai.core.browser import browser_live as bl


class _Hub:
    """Stand-in for a BrowserHub (identity is all the lock cares about)."""


def _fresh() -> bl.LiveControl:
    return bl.LiveControl()


def test_attached_browser_is_watchable_even_when_not_in_the_hub_cache() -> None:
    from argusai.core.browser.browser_pool import (
        BrowserHub,
        set_attached_hub,
        watchable_browser_hubs,
    )
    import argusai.core.browser.browser_pool as pool

    attached = BrowserHub(attached_endpoint="http://127.0.0.1:9222")
    member = BrowserHub(profile_name="member-a")
    member._pages_served = 1
    previous_attached = pool._ATTACHED_HUB
    previous_hubs = dict(pool._HUBS)
    try:
        pool._HUBS.clear()
        pool._HUBS["member"] = member
        set_attached_hub(attached)
        watched = watchable_browser_hubs()
    finally:
        set_attached_hub(previous_attached)
        pool._HUBS.clear()
        pool._HUBS.update(previous_hubs)
    assert attached in watched
    assert member in watched


def test_default_agent_mode_blocks_user_input_but_not_agent() -> None:
    ctrl = _fresh()
    hub = _Hub()
    ctrl.bind(hub)
    assert ctrl.snapshot()["mode"] == "agent"
    # Agent may serve pages; user does not hold control.
    assert not ctrl.blocks_agent(hub)
    assert not ctrl.user_holds(hub)


def test_agent_enter_exit_tracks_busy() -> None:
    ctrl = _fresh()
    hub = _Hub()
    ctrl.bind(hub)
    ctrl.agent_enter(hub)
    assert ctrl.snapshot()["agent_busy"] is True
    ctrl.agent_exit(hub)
    # Still "busy" within the idle grace window right after exit.
    assert ctrl.snapshot()["agent_busy"] is True


def test_user_cannot_take_while_agent_busy_without_force() -> None:
    ctrl = _fresh()
    hub = _Hub()
    ctrl.bind(hub)
    ctrl.agent_enter(hub)  # in-flight op
    ok, reason = ctrl.can_user_take(force=False)
    assert ok is False and reason == "agent_busy"
    took = ctrl.take(force=False)
    assert took["ok"] is False
    assert ctrl.snapshot()["mode"] == "agent"


def test_force_takeover_grabs_control_mid_operation() -> None:
    ctrl = _fresh()
    hub = _Hub()
    ctrl.bind(hub)
    ctrl.agent_enter(hub)
    took = ctrl.take(force=True)
    assert took["ok"] is True
    assert ctrl.snapshot()["mode"] == "user"
    # Now the agent's next page acquisition must raise.
    assert ctrl.blocks_agent(hub) is True
    with pytest.raises(bl.BrowserControlHeld):
        ctrl.agent_enter(hub)


def test_user_can_take_after_agent_goes_idle() -> None:
    ctrl = _fresh()
    hub = _Hub()
    ctrl.bind(hub)
    ctrl.agent_enter(hub)
    ctrl.agent_exit(hub)
    # Force the idle timestamp into the past so the grace window elapses.
    ctrl._last_agent_ts = time.monotonic() - (bl.IDLE_GRACE_SECONDS + 0.5)
    ok, reason = ctrl.can_user_take(force=False)
    assert ok is True and reason == "agent_idle"


def test_release_hands_back_to_agent() -> None:
    ctrl = _fresh()
    hub = _Hub()
    ctrl.bind(hub)
    ctrl.take(force=True)
    assert ctrl.snapshot()["mode"] == "user"
    ctrl.release()
    snap = ctrl.snapshot()
    assert snap["mode"] == "agent"
    assert ctrl.blocks_agent(hub) is False


def test_lock_is_scoped_to_bound_hub() -> None:
    ctrl = _fresh()
    hub_a, hub_b = _Hub(), _Hub()
    ctrl.bind(hub_a)
    ctrl.take(force=True)
    # Another hub the agent might use elsewhere is unaffected.
    assert ctrl.blocks_agent(hub_b) is False
    ctrl.agent_enter(hub_b)  # must not raise
    ctrl.agent_exit(hub_b)


def test_no_viewer_means_no_takeover() -> None:
    ctrl = _fresh()
    ok, reason = ctrl.can_user_take(force=False)
    assert ok is False and reason == "no_viewer"


def test_build_mouse_event_click_and_wheel() -> None:
    down = bl.build_mouse_event({"kind": "down", "x": 12.5, "y": 30, "button": 0, "buttons": 1, "clickCount": 1})
    assert down["type"] == "mousePressed"
    assert down["button"] == "left"
    assert down["x"] == 12.5 and down["y"] == 30.0
    assert down["clickCount"] == 1

    wheel = bl.build_mouse_event({"kind": "wheel", "x": 5, "y": 5, "deltaX": 0, "deltaY": -120})
    assert wheel["type"] == "mouseWheel"
    assert wheel["deltaY"] == -120.0
    assert "button" not in wheel

    move = bl.build_mouse_event({"kind": "move", "x": 1, "y": 2, "buttons": 0})
    assert move["type"] == "mouseMoved"
    assert move["button"] == "none"


def test_build_mouse_event_rejects_unknown_kind() -> None:
    with pytest.raises(ValueError):
        bl.build_mouse_event({"kind": "teleport", "x": 0, "y": 0})


def test_build_key_events_text_and_special() -> None:
    text = bl.build_key_events({"kind": "text", "text": "hi"})
    assert text == [{"_method": "Input.insertText", "text": "hi"}]

    key = bl.build_key_events({"kind": "key", "key": "Enter", "code": "Enter"})
    assert [e["type"] for e in key] == ["keyDown", "keyUp"]
    assert all(e["_method"] == "Input.dispatchKeyEvent" for e in key)

    down = bl.build_key_events({"kind": "keydown", "key": "Backspace", "code": "Backspace"})
    assert len(down) == 1 and down[0]["type"] == "keyDown"


def test_dom_button_mapping() -> None:
    assert bl.dom_button_name(0) == "left"
    assert bl.dom_button_name(1) == "middle"
    assert bl.dom_button_name(2) == "right"
    assert bl.dom_button_name("weird") == "left"
    assert bl.dom_buttons_mask(5) == 5
    assert bl.dom_buttons_mask(None) == 0


def test_managed_hub_parks_latest_meaningful_page_between_calls() -> None:
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from argusai.core.browser.browser_pool import BrowserHub

    def _make_page(url: str) -> MagicMock:
        p = MagicMock()
        p.url = url
        closed = {"v": False}
        p.is_closed = lambda: closed["v"]

        async def _close() -> None:
            closed["v"] = True

        p.close = AsyncMock(side_effect=_close)
        return p

    hub = BrowserHub(profile_name="managed-park")
    page_1 = _make_page("https://target.example/login")
    page_blank = _make_page("about:blank")
    page_2 = _make_page("https://target.example/dashboard")

    async def _run() -> None:
        # First meaningful page is parked instead of closed immediately.
        await hub._retire_or_park_page_inside_loop(page_1)
        assert hub._idle_page is page_1
        assert page_1.close.await_count == 0

        # A throwaway about:blank call closes itself without evicting page_1.
        await hub._retire_or_park_page_inside_loop(page_blank)
        assert hub._idle_page is page_1
        assert page_blank.close.await_count == 1
        assert page_1.close.await_count == 0

        # Next meaningful page replaces page_1 and closes the old parked page.
        await hub._retire_or_park_page_inside_loop(page_2)
        assert hub._idle_page is page_2
        assert page_1.close.await_count == 1
        assert page_2.close.await_count == 0

    asyncio.run(_run())


def test_attached_hub_still_closes_scratch_page() -> None:
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from argusai.core.browser.browser_pool import BrowserHub

    hub = BrowserHub(attached_endpoint="http://127.0.0.1:9222")
    page = MagicMock()
    page.url = "https://target.example/"
    page.is_closed = lambda: False
    page.close = AsyncMock()

    asyncio.run(hub._retire_or_park_page_inside_loop(page))
    page.close.assert_awaited_once()
    assert hub._idle_page is None


def test_thumbnails_return_cached_tabs_while_init_lock_or_busy() -> None:
    import asyncio
    from argusai.core.browser.browser_pool import BrowserHub

    hub = BrowserHub(profile_name="cache-test")
    sample = [{"hub_id": hub.hub_id, "target_id": "T1", "title": "App", "url": "https://app.test/", "ai_owned": True, "index": 0, "thumb": "abc"}]
    hub._store_cached_thumbs(sample)

    async def _run() -> None:
        hub._init_lock = asyncio.Lock()
        async with hub._init_lock:
            tabs, stale = await hub._thumbnails_inside(12, 45, 0.4)
        assert stale is True
        assert len(tabs) == 1 and tabs[0]["target_id"] == "T1"

    asyncio.run(_run())


def test_set_attached_hub_swaps_atomically_without_detached_event() -> None:
    from unittest.mock import MagicMock
    import argusai.core.browser.browser_pool as pool

    events: list[tuple[str, dict]] = []
    hub_a = pool.BrowserHub(attached_endpoint="http://127.0.0.1:9222")
    hub_b = pool.BrowserHub(attached_endpoint="http://127.0.0.1:9223")
    hub_a.shutdown = MagicMock()

    prev_attached = pool._ATTACHED_HUB
    prev_active = pool._ACTIVE_HUB
    prev_notify = pool._UI_NOTIFY
    try:
        pool.set_browser_ui_notify(lambda ch, payload: events.append((ch, dict(payload))))
        pool.set_attached_hub(hub_a)
        events.clear()
        prev = pool.set_attached_hub(hub_b, shutdown_previous=True)
        assert prev is hub_a
        assert pool.get_attached_hub() is hub_b
        hub_a.shutdown.assert_called_once()
        assert all(payload.get("reason") != "detached" for _, payload in events)
        assert hub_b in pool.watchable_browser_hubs()
    finally:
        pool.set_browser_ui_notify(prev_notify)
        pool._ATTACHED_HUB = prev_attached
        pool._ACTIVE_HUB = prev_active


def test_browser_mixin_multi_hub_routing_and_error_preservation() -> None:
    from unittest.mock import MagicMock
    from argusai.gui.browser import BrowserMixin
    from argusai.core.browser.browser_pool import BrowserHub

    hub_a = BrowserHub(profile_name="hub-a")
    hub_b = BrowserHub(profile_name="hub-b")
    hub_a._pages_served = 1
    hub_b._pages_served = 1
    hub_b._store_cached_thumbs([{"hub_id": hub_b.hub_id, "target_id": "TB1", "title": "B", "url": "https://b.test", "thumb": "xyz"}])
    hub_a.live_thumbnails = MagicMock(return_value={"ok": False, "error": "timeout", "tabs": []})
    hub_b.live_thumbnails = MagicMock(return_value={"ok": False, "error": "timeout", "tabs": []})
    hub_b.start_live_view = MagicMock(return_value={"ok": True, "hub_id": hub_b.hub_id, "target_id": "TB1"})

    mixin = BrowserMixin()
    mixin._live_hubs = MagicMock(return_value=[hub_a, hub_b])

    # When every hub errors with zero tabs, surface ok=False so UI keeps last good grid.
    res_err = mixin.browser_live_thumbnails()
    assert res_err["ok"] is False
    assert res_err["available"] is True

    # Selecting target TB1 routes start_live_view to hub_b, not hub_a.
    res_start = mixin.browser_live_start({"target_id": "TB1"})
    assert res_start["ok"] is True
    hub_b.start_live_view.assert_called_once()
    assert mixin._live_hub() is hub_b

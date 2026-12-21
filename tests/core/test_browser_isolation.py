"""BrowserHub scope isolation and child attached-browser guard tests."""

from __future__ import annotations

import atexit
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

import argusai.core.browser.browser_pool as pool


@pytest.fixture()
def isolated_browser_pool():
    """Snapshot and restore global BrowserHub registries without launching Playwright."""
    with pool._HUB_LOCK:
        previous_hubs = dict(pool._HUBS)
        previous_attached = pool._ATTACHED_HUB
        pool._HUBS.clear()
        pool._ATTACHED_HUB = None
    with pool._ACTIVE_LOCK:
        previous_active = pool._ACTIVE_HUB
        pool._ACTIVE_HUB = None
    previous_hub_ids = {id(h) for h in previous_hubs.values()}
    try:
        yield
    finally:
        with pool._HUB_LOCK:
            created_hubs = [h for h in pool._HUBS.values() if id(h) not in previous_hub_ids]
            pool._HUBS.clear()
            pool._HUBS.update(previous_hubs)
            pool._ATTACHED_HUB = previous_attached
        with pool._ACTIVE_LOCK:
            pool._ACTIVE_HUB = previous_active
        for hub in created_hubs:
            atexit.unregister(hub.shutdown)
            assert hub._thread is None
            assert hub._pw is None


def test_get_browser_hub_isolates_distinct_scopes(isolated_browser_pool) -> None:
    hub_default = pool.get_browser_hub()
    hub_empty = pool.get_browser_hub(scope_key="")
    hub_a = pool.get_browser_hub(scope_key="a")
    hub_a_again = pool.get_browser_hub(scope_key="a")
    hub_b = pool.get_browser_hub(scope_key="b")

    assert hub_default is hub_empty
    assert hub_a is hub_a_again
    assert hub_a is not hub_b
    assert hub_a is not hub_default
    assert hub_b is not hub_default


def test_browser_hub_scope_contextvar_isolates_concurrent_lookups_and_restores(
    isolated_browser_pool,
) -> None:
    hub_default = pool.get_browser_hub()
    barrier = threading.Barrier(2)

    def resolve_in_scope(scope: str) -> tuple[pool.BrowserHub, pool.BrowserHub, pool.BrowserHub]:
        token = pool.browser_hub_scope.set(scope)
        try:
            barrier.wait(timeout=5.0)
            scoped_hub = pool.get_browser_hub()
            override_hub = pool.get_browser_hub(scope_key="explicit-override")
        finally:
            pool.browser_hub_scope.reset(token)
        restored_hub = pool.get_browser_hub()
        return scoped_hub, override_hub, restored_hub

    with ThreadPoolExecutor(max_workers=2) as executor:
        fut_a = executor.submit(resolve_in_scope, "worker-a")
        fut_b = executor.submit(resolve_in_scope, "worker-b")
        hub_a, override_a, restored_a = fut_a.result()
        hub_b, override_b, restored_b = fut_b.result()

    assert hub_a is not hub_b
    assert hub_a is not hub_default
    assert hub_b is not hub_default
    assert override_a is override_b
    assert override_a is not hub_a
    assert override_a is not hub_b
    assert restored_a is hub_default
    assert restored_b is hub_default

    # Verify nested ContextVar set/reset restoration in the current context.
    token_outer = pool.browser_hub_scope.set("outer")
    try:
        hub_outer = pool.get_browser_hub()
        token_inner = pool.browser_hub_scope.set("inner")
        try:
            hub_inner = pool.get_browser_hub()
            assert hub_inner is not hub_outer
        finally:
            pool.browser_hub_scope.reset(token_inner)
        assert pool.get_browser_hub() is hub_outer
    finally:
        pool.browser_hub_scope.reset(token_outer)
    assert pool.get_browser_hub() is hub_default


def test_child_browser_isolation_blocks_implicit_attached_hub_redirect(
    isolated_browser_pool,
) -> None:
    attached = pool.BrowserHub(attached_endpoint="http://127.0.0.1:9222")
    pool.set_attached_hub(attached)

    assert pool.get_browser_hub() is attached
    assert pool.get_browser_hub(scope_key="member-a") is attached

    token = pool.child_browser_isolation.set(True)
    try:
        child_default = pool.get_browser_hub()
        child_scoped = pool.get_browser_hub(scope_key="child-1")
        child_explicit_allow = pool.get_browser_hub(allow_attached=True)
        child_explicit_deny = pool.get_browser_hub(allow_attached=False)

        assert child_default is not attached
        assert child_scoped is not attached
        assert child_scoped is not child_default
        assert child_explicit_allow is attached
        assert child_explicit_deny is child_default
    finally:
        pool.child_browser_isolation.reset(token)

    assert pool.get_browser_hub() is attached
    assert pool.get_browser_hub(allow_attached=False) is child_default
    assert attached._thread is None
    assert attached._pw is None

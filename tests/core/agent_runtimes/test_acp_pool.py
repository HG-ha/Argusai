"""Unit tests for the ACP warm process pool and run_acp_turn integration."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from argusai.core.agent_runtimes import (
    ACPRuntimePool,
    AgentRuntimeConfig,
    SessionRuntimeBinding,
    acp_turn,
    get_acp_runtime_pool,
    run_acp_turn,
    shutdown_acp_runtime_pool,
)
from argusai.core.agent_runtimes.acp_pool import make_pool_key


def _runtime(
    runtime_id: str = "codex-acp",
    *,
    command: str = "codex-acp",
    args: tuple[str, ...] = (),
) -> AgentRuntimeConfig:
    return AgentRuntimeConfig(
        id=runtime_id,
        name=runtime_id,
        backend="acp",
        command=command,
        args=args,
    )


class _FakePoolProcess:
    def __init__(self, label: str = "p") -> None:
        self.label = label
        self.closed = False
        self.close_calls = 0
        self.close_loop: asyncio.AbstractEventLoop | None = None
        self.callbacks = SimpleNamespace(_event_sink=None, _permission_handler=None)

    async def close(self) -> None:
        self.closed = True
        self.close_calls += 1
        self.close_loop = asyncio.get_running_loop()


class _FakeConnection:
    def __init__(self, callbacks: Any, reply_prefix: str = "reply") -> None:
        self._callbacks = callbacks
        self._reply_prefix = reply_prefix
        self.prompt_calls = 0
        self.new_session_calls = 0
        self.load_session_calls = 0
        self.cancel_calls = 0

    async def new_session(self, cwd: str, *, mcp_servers: list[Any] | None = None) -> dict[str, Any]:
        del cwd, mcp_servers
        self.new_session_calls += 1
        return {"sessionId": f"sess-{self.new_session_calls}"}

    async def load_session(
        self,
        cwd: str,
        session_id: str,
        *,
        mcp_servers: list[Any] | None = None,
    ) -> dict[str, Any]:
        del cwd, mcp_servers
        self.load_session_calls += 1
        return {"sessionId": session_id}

    async def prompt(self, session_id: str, blocks: list[Any]) -> dict[str, Any]:
        del blocks
        self.prompt_calls += 1
        sink = getattr(self._callbacks, "_event_sink", None)
        if sink is not None:
            sink({
                "type": "acp_session_update",
                "session_id": session_id,
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": f"{self._reply_prefix}-{self.prompt_calls}"},
                },
            })
        return {"stopReason": "end_turn"}

    async def cancel(self, session_id: str) -> None:
        del session_id
        self.cancel_calls += 1


class _FakeACPTurnProcess:
    instances: list["_FakeACPTurnProcess"] = []

    def __init__(
        self,
        runtime: AgentRuntimeConfig,
        *,
        event_sink: Any = None,
        permission_handler: Any = None,
        cwd: str = "",
    ) -> None:
        self.runtime = runtime
        self.cwd = cwd
        self.callbacks = SimpleNamespace(
            _event_sink=event_sink,
            _permission_handler=permission_handler,
        )
        self.process: Any = SimpleNamespace(returncode=None)
        self.connection: _FakeConnection | None = None
        self.initialize_calls = 0
        self.close_calls = 0
        self._initialize_payload: dict[str, Any] | None = None
        self.instances.append(self)

    async def initialize(self, *, timeout_seconds: float = 12.0) -> dict[str, Any]:
        del timeout_seconds
        self.initialize_calls += 1
        self.connection = _FakeConnection(self.callbacks, reply_prefix=f"inst{len(self.instances)}")
        return {
            "protocolVersion": 1,
            "agentCapabilities": {"loadSession": True},
        }

    async def close(self) -> None:
        self.close_calls += 1
        self.connection = None
        self.process = None


def test_acquire_reuse_and_release_clears_callbacks(tmp_path) -> None:
    async def _run() -> None:
        now = [100.0]
        pool = ACPRuntimePool(max_entries=4, idle_ttl_seconds=60.0, clock=lambda: now[0])
        rt = _runtime()
        loop = asyncio.get_running_loop()
        created: list[_FakePoolProcess] = []

        def factory() -> _FakePoolProcess:
            proc = _FakePoolProcess(f"p{len(created)}")
            created.append(proc)
            return proc

        p1, reused1 = await pool.acquire(rt, owner_key="s1", cwd=str(tmp_path), loop=loop, factory=factory)
        assert not reused1
        assert p1 is created[0]
        p1.callbacks._event_sink = lambda _: None
        p1.callbacks._permission_handler = lambda _: "deny"

        snap_busy = pool.snapshot()
        assert len(snap_busy) == 1
        assert snap_busy[0]["busy"] is True
        assert snap_busy[0]["turns_served"] == 0

        key = make_pool_key(rt.id, str(tmp_path), "s1")
        await pool.release(key, healthy=True, acp_session_id="acp-1", process=p1)
        assert p1.callbacks._event_sink is None
        assert p1.callbacks._permission_handler is None

        now[0] += 12.5
        snap_idle = pool.snapshot()
        assert snap_idle[0]["busy"] is False
        assert snap_idle[0]["turns_served"] == 1
        assert snap_idle[0]["acp_session_id"] == "acp-1"
        assert snap_idle[0]["idle_seconds"] == 12.5

        p2, reused2 = await pool.acquire(rt, owner_key="s1", cwd=str(tmp_path), loop=loop, factory=factory)
        assert reused2
        assert p2 is p1
        assert len(created) == 1

        await pool.shutdown_all()
        assert p1.closed is True

    asyncio.run(_run())


def test_lru_eviction_skips_busy_and_evicts_oldest_idle(tmp_path) -> None:
    async def _run() -> None:
        now = [0.0]
        pool = ACPRuntimePool(max_entries=2, idle_ttl_seconds=600.0, clock=lambda: now[0])
        rt = _runtime()
        loop = asyncio.get_running_loop()
        created: dict[str, _FakePoolProcess] = {}

        def make_factory(label: str):
            def _create() -> _FakePoolProcess:
                proc = _FakePoolProcess(label)
                created[label] = proc
                return proc
            return _create

        p1, _ = await pool.acquire(rt, owner_key="o1", cwd=str(tmp_path), loop=loop, factory=make_factory("p1"))
        await pool.release(make_pool_key(rt.id, str(tmp_path), "o1"), healthy=True, process=p1)
        now[0] += 1.0

        p2, _ = await pool.acquire(rt, owner_key="o2", cwd=str(tmp_path), loop=loop, factory=make_factory("p2"))
        await pool.release(make_pool_key(rt.id, str(tmp_path), "o2"), healthy=True, process=p2)
        now[0] += 1.0

        # Touch o1 so o2 becomes the least-recently-used idle entry.
        p1_again, reused = await pool.acquire(rt, owner_key="o1", cwd=str(tmp_path), loop=loop, factory=make_factory("p1-new"))
        assert reused and p1_again is p1
        # Keep o1 busy while acquiring o3; o2 must be evicted instead of busy o1.
        p3, reused3 = await pool.acquire(rt, owner_key="o3", cwd=str(tmp_path), loop=loop, factory=make_factory("p3"))
        assert not reused3
        assert created["p2"].closed is True
        assert created["p1"].closed is False
        assert p3.closed is False

        owners = {item["owner_key"] for item in pool.snapshot()}
        assert owners == {"o1", "o3"}
        await pool.shutdown_all()

    asyncio.run(_run())


def test_idle_ttl_pruning(tmp_path) -> None:
    async def _run() -> None:
        now = [10.0]
        pool = ACPRuntimePool(max_entries=4, idle_ttl_seconds=30.0, clock=lambda: now[0])
        rt = _runtime()
        loop = asyncio.get_running_loop()

        p_old, _ = await pool.acquire(rt, owner_key="old", cwd=str(tmp_path), loop=loop, factory=lambda: _FakePoolProcess("old"))
        await pool.release(make_pool_key(rt.id, str(tmp_path), "old"), healthy=True, process=p_old)

        now[0] = 25.0
        p_fresh, _ = await pool.acquire(rt, owner_key="fresh", cwd=str(tmp_path), loop=loop, factory=lambda: _FakePoolProcess("fresh"))
        await pool.release(make_pool_key(rt.id, str(tmp_path), "fresh"), healthy=True, process=p_fresh)

        now[0] = 41.0  # old idle = 31s (>=30), fresh idle = 16s (<30)
        pruned = await pool.prune_idle()
        assert pruned == 1
        assert p_old.closed is True
        assert p_fresh.closed is False
        assert [item["owner_key"] for item in pool.snapshot()] == ["fresh"]

        await pool.shutdown_all()

    asyncio.run(_run())


def test_unhealthy_release_and_owner_eviction(tmp_path) -> None:
    async def _run() -> None:
        pool = ACPRuntimePool(max_entries=8, idle_ttl_seconds=600.0)
        rt1 = _runtime("rt1")
        rt2 = _runtime("rt2")
        loop = asyncio.get_running_loop()

        p_bad, _ = await pool.acquire(rt1, owner_key="u1", cwd=str(tmp_path), loop=loop, factory=lambda: _FakePoolProcess("bad"))
        await pool.release(make_pool_key(rt1.id, str(tmp_path), "u1"), healthy=False, process=p_bad)
        assert p_bad.closed is True
        assert pool.snapshot() == []

        p_a, _ = await pool.acquire(rt1, owner_key="alice", cwd=str(tmp_path), loop=loop, factory=lambda: _FakePoolProcess("a"))
        p_b, _ = await pool.acquire(rt2, owner_key="alice", cwd=str(tmp_path), loop=loop, factory=lambda: _FakePoolProcess("b"))
        p_c, _ = await pool.acquire(rt1, owner_key="bob", cwd=str(tmp_path), loop=loop, factory=lambda: _FakePoolProcess("c"))
        await pool.release(make_pool_key(rt1.id, str(tmp_path), "alice"), healthy=True, process=p_a)
        await pool.release(make_pool_key(rt2.id, str(tmp_path), "alice"), healthy=True, process=p_b)
        await pool.release(make_pool_key(rt1.id, str(tmp_path), "bob"), healthy=True, process=p_c)

        removed = await pool.evict_owner("alice")
        assert removed == 2
        assert p_a.closed is True and p_b.closed is True
        assert p_c.closed is False

        assert await pool.evict(make_pool_key(rt1.id, str(tmp_path), "bob")) is True
        assert await pool.evict(make_pool_key(rt1.id, str(tmp_path), "bob")) is False
        assert p_c.closed is True

    asyncio.run(_run())


def test_loop_mismatch_drops_closed_foreign_loop_without_cross_loop_close(tmp_path) -> None:
    pool = ACPRuntimePool(max_entries=4, idle_ttl_seconds=600.0)
    rt = _runtime()
    old_proc = _FakePoolProcess("old-loop")

    async def _seed_old_loop() -> None:
        loop_a = asyncio.get_running_loop()
        p, reused = await pool.acquire(rt, owner_key="s1", cwd=str(tmp_path), loop=loop_a, factory=lambda: old_proc)
        assert not reused and p is old_proc
        await pool.release(make_pool_key(rt.id, str(tmp_path), "s1"), healthy=True, process=old_proc)

    asyncio.run(_seed_old_loop())
    assert pool.snapshot()[0]["loop_closed"] is True

    new_proc = _FakePoolProcess("new-loop")

    async def _acquire_new_loop() -> None:
        loop_b = asyncio.get_running_loop()
        p, reused = await pool.acquire(rt, owner_key="s1", cwd=str(tmp_path), loop=loop_b, factory=lambda: new_proc)
        assert not reused
        assert p is new_proc
        # Foreign closed-loop process must NOT have been awaited on loop_b.
        assert old_proc.close_calls == 0
        await pool.shutdown_all()
        assert new_proc.closed is True

    asyncio.run(_acquire_new_loop())


def test_loop_mismatch_schedules_close_on_running_foreign_loop(tmp_path) -> None:
    pool = ACPRuntimePool(max_entries=4, idle_ttl_seconds=600.0)
    rt = _runtime()
    old_proc = _FakePoolProcess("bg-loop")
    ready = threading.Event()
    stop = threading.Event()
    loop_holder: list[asyncio.AbstractEventLoop] = []

    def _run_bg() -> None:
        bg_loop = asyncio.new_event_loop()
        asyncio.set_event_loop(bg_loop)
        loop_holder.append(bg_loop)

        async def _worker() -> None:
            p, _ = await pool.acquire(rt, owner_key="s1", cwd=str(tmp_path), loop=bg_loop, factory=lambda: old_proc)
            await pool.release(make_pool_key(rt.id, str(tmp_path), "s1"), healthy=True, process=p)
            ready.set()
            while not stop.is_set():
                await asyncio.sleep(0.01)

        bg_loop.run_until_complete(_worker())
        bg_loop.close()

    thread = threading.Thread(target=_run_bg, daemon=True)
    thread.start()
    assert ready.wait(timeout=5.0)
    try:
        async def _replace() -> None:
            fg_loop = asyncio.get_running_loop()
            new_proc = _FakePoolProcess("fg-loop")
            p, reused = await pool.acquire(rt, owner_key="s1", cwd=str(tmp_path), loop=fg_loop, factory=lambda: new_proc)
            assert not reused and p is new_proc
            deadline = time.monotonic() + 2.0
            while not old_proc.closed and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert old_proc.closed is True
            assert old_proc.close_loop is loop_holder[0]
            await pool.shutdown_all()

        asyncio.run(_replace())
    finally:
        stop.set()
        thread.join(timeout=5.0)


def test_busy_collision_spawns_fresh_and_displaced_release_closes_old(tmp_path) -> None:
    async def _run() -> None:
        pool = ACPRuntimePool(max_entries=4, idle_ttl_seconds=600.0)
        rt = _runtime()
        loop = asyncio.get_running_loop()
        p1 = _FakePoolProcess("p1")
        p2 = _FakePoolProcess("p2")

        got1, reused1 = await pool.acquire(rt, owner_key="s1", cwd=str(tmp_path), loop=loop, factory=lambda: p1)
        assert not reused1 and got1 is p1

        got2, reused2 = await pool.acquire(rt, owner_key="s1", cwd=str(tmp_path), loop=loop, factory=lambda: p2)
        assert not reused2 and got2 is p2
        assert p1.closed is False  # not killed mid-flight

        key = make_pool_key(rt.id, str(tmp_path), "s1")
        await pool.release(key, healthy=True, process=p1)
        assert p1.closed is True
        assert pool.snapshot()[0]["busy"] is True  # p2 still active

        await pool.release(key, healthy=True, process=p2)
        assert p2.closed is False
        assert pool.snapshot()[0]["busy"] is False
        await pool.shutdown_all()

    asyncio.run(_run())


def test_runtime_config_change_replaces_warm_entry(tmp_path) -> None:
    async def _run() -> None:
        pool = ACPRuntimePool(max_entries=4, idle_ttl_seconds=600.0)
        loop = asyncio.get_running_loop()
        rt_v1 = _runtime(command="agent-v1")
        rt_v2 = _runtime(command="agent-v2")
        p1 = _FakePoolProcess("v1")
        p2 = _FakePoolProcess("v2")

        got1, _ = await pool.acquire(rt_v1, owner_key="s1", cwd=str(tmp_path), loop=loop, factory=lambda: p1)
        await pool.release(make_pool_key(rt_v1.id, str(tmp_path), "s1"), healthy=True, process=got1)

        got2, reused = await pool.acquire(rt_v2, owner_key="s1", cwd=str(tmp_path), loop=loop, factory=lambda: p2)
        assert not reused and got2 is p2
        assert p1.closed is True
        await pool.shutdown_all()

    asyncio.run(_run())


def test_snapshot_is_json_safe_and_singleton_shutdown(tmp_path) -> None:
    shutdown_acp_runtime_pool()
    pool = get_acp_runtime_pool()
    assert get_acp_runtime_pool() is pool

    async def _seed() -> None:
        rt = _runtime()
        p = _FakePoolProcess("singleton")
        await pool.acquire(rt, owner_key="owner-1", cwd=str(tmp_path), loop=asyncio.get_running_loop(), factory=lambda: p)
        await pool.release(make_pool_key(rt.id, str(tmp_path), "owner-1"), healthy=True, acp_session_id="sess-9", process=p)
        snap = pool.snapshot()
        encoded = json.dumps(snap)
        decoded = json.loads(encoded)
        assert len(decoded) == 1
        entry = decoded[0]
        assert set(entry.keys()) == {
            "runtime_id",
            "cwd",
            "owner_key",
            "acp_session_id",
            "created_at",
            "last_used_at",
            "idle_seconds",
            "turns_served",
            "busy",
            "alive",
            "loop_closed",
        }
        assert entry["runtime_id"] == "codex-acp"
        assert entry["owner_key"] == "owner-1"
        assert entry["acp_session_id"] == "sess-9"
        assert entry["turns_served"] == 1
        assert entry["busy"] is False
        assert entry["alive"] is True

    asyncio.run(_seed())
    shutdown_acp_runtime_pool()
    assert get_acp_runtime_pool() is not pool
    shutdown_acp_runtime_pool()


def test_run_acp_turn_keep_alive_reuses_and_skips_second_initialize(monkeypatch, tmp_path) -> None:
    _FakeACPTurnProcess.instances = []
    monkeypatch.setattr(acp_turn, "ACPAgentProcess", _FakeACPTurnProcess)
    shutdown_acp_runtime_pool()

    async def _run() -> None:
        rt = _runtime()
        binding = SessionRuntimeBinding(runtime_id=rt.id, workspace_mode="project", project_dir=str(tmp_path))

        res1 = await run_acp_turn(
            rt,
            binding,
            message="first",
            cwd=str(tmp_path),
            pool_key="session-warm",
            keep_alive=True,
        )
        assert res1.ok is True
        assert res1.text == "inst1-1"
        assert len(_FakeACPTurnProcess.instances) == 1
        proc = _FakeACPTurnProcess.instances[0]
        assert proc.initialize_calls == 1
        assert proc.close_calls == 0

        res2 = await run_acp_turn(
            rt,
            binding,
            message="second",
            cwd=str(tmp_path),
            pool_key="session-warm",
            keep_alive=True,
        )
        assert res2.ok is True
        assert res2.text == "inst1-2"
        assert len(_FakeACPTurnProcess.instances) == 1
        assert proc.initialize_calls == 1
        assert proc.close_calls == 0

        snap = get_acp_runtime_pool().snapshot()
        assert len(snap) == 1
        assert snap[0]["turns_served"] == 2
        assert snap[0]["acp_session_id"] == res2.acp_session_id

        # Default keep_alive=False still performs one-shot close and leaves pool untouched.
        res3 = await run_acp_turn(
            rt,
            binding,
            message="oneshot",
            cwd=str(tmp_path),
            pool_key="session-warm",
            keep_alive=False,
        )
        assert res3.ok is True
        assert res3.text == "inst2-1"
        assert len(_FakeACPTurnProcess.instances) == 2
        assert _FakeACPTurnProcess.instances[1].close_calls == 1

        # Error during prompt must evict and close the pooled process.
        async def _boom(session_id: str, blocks: list[Any]) -> dict[str, Any]:
            del session_id, blocks
            raise RuntimeError("boom")

        assert proc.connection is not None
        monkeypatch.setattr(proc.connection, "prompt", _boom)
        res4 = await run_acp_turn(
            rt,
            binding,
            message="fail",
            cwd=str(tmp_path),
            pool_key="session-warm",
            keep_alive=True,
        )
        assert res4.ok is False
        assert res4.error_code == "acp_turn_failed"
        assert proc.close_calls == 1
        assert get_acp_runtime_pool().snapshot() == []

    try:
        asyncio.run(_run())
    finally:
        shutdown_acp_runtime_pool()


def test_run_acp_turn_keep_alive_timeout_and_cancel_evict(monkeypatch, tmp_path) -> None:
    _FakeACPTurnProcess.instances = []
    monkeypatch.setattr(acp_turn, "ACPAgentProcess", _FakeACPTurnProcess)
    shutdown_acp_runtime_pool()

    async def _run() -> None:
        rt = _runtime()
        binding = SessionRuntimeBinding(runtime_id=rt.id, workspace_mode="project", project_dir=str(tmp_path))

        # Patch prompt to raise TimeoutError.
        orig_init = _FakeACPTurnProcess.initialize

        async def _init_with_timeout(self, *, timeout_seconds: float = 12.0) -> dict[str, Any]:
            res = await orig_init(self, timeout_seconds=timeout_seconds)

            async def _slow_timeout(session_id: str, blocks: list[Any]) -> dict[str, Any]:
                del session_id, blocks
                raise asyncio.TimeoutError()

            assert self.connection is not None
            self.connection.prompt = _slow_timeout  # type: ignore[method-assign]
            return res

        monkeypatch.setattr(_FakeACPTurnProcess, "initialize", _init_with_timeout)
        res = await run_acp_turn(
            rt,
            binding,
            message="timeout",
            cwd=str(tmp_path),
            pool_key="session-timeout",
            keep_alive=True,
        )
        assert res.ok is False
        assert res.error_code == "acp_turn_timeout"
        assert len(_FakeACPTurnProcess.instances) == 1
        assert _FakeACPTurnProcess.instances[0].close_calls == 1
        assert get_acp_runtime_pool().snapshot() == []

        # Patch prompt to raise CancelledError (BaseException path).
        async def _init_with_cancel(self, *, timeout_seconds: float = 12.0) -> dict[str, Any]:
            res_init = await orig_init(self, timeout_seconds=timeout_seconds)

            async def _cancelled(session_id: str, blocks: list[Any]) -> dict[str, Any]:
                del session_id, blocks
                raise asyncio.CancelledError()

            assert self.connection is not None
            self.connection.prompt = _cancelled  # type: ignore[method-assign]
            return res_init

        monkeypatch.setattr(_FakeACPTurnProcess, "initialize", _init_with_cancel)
        with pytest.raises(asyncio.CancelledError):
            await run_acp_turn(
                rt,
                binding,
                message="cancel",
                cwd=str(tmp_path),
                pool_key="session-cancel",
                keep_alive=True,
            )
        assert len(_FakeACPTurnProcess.instances) == 2
        assert _FakeACPTurnProcess.instances[1].close_calls == 1
        assert get_acp_runtime_pool().snapshot() == []

    try:
        asyncio.run(_run())
    finally:
        shutdown_acp_runtime_pool()

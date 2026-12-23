"""Warm process pool for reusable ACP subprocesses."""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import inspect
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .acp_runtime import ACPAgentProcess, terminate_process_tree_sync
from .models import AgentRuntimeConfig

PoolKey = tuple[str, str, str]  # (runtime_id, cwd, owner_key)


def normalize_pool_cwd(cwd: str) -> str:
    """Normalize a workspace path for stable pool keying."""
    raw = str(cwd or "").strip()
    if not raw:
        return ""
    try:
        return str(Path(raw).expanduser().resolve())
    except (OSError, ValueError):
        return raw


def make_pool_key(runtime_id: str, cwd: str, owner_key: str) -> PoolKey:
    """Build the canonical ``(runtime_id, cwd, owner_key)`` tuple key."""
    return (
        str(runtime_id or "").strip(),
        normalize_pool_cwd(cwd),
        str(owner_key or "").strip(),
    )


def _normalize_key(key: PoolKey) -> PoolKey:
    return make_pool_key(key[0], key[1], key[2])


def _runtime_fingerprint(runtime: AgentRuntimeConfig) -> tuple[Any, ...]:
    return (
        runtime.id,
        runtime.backend,
        runtime.command,
        tuple(runtime.args),
        tuple(sorted((str(k), str(v)) for k, v in (runtime.env or {}).items())),
        runtime.cwd,
    )


def _clear_process_callbacks(process: Any) -> None:
    """Release turn-scoped callback closures while a process sits idle."""
    callbacks = getattr(process, "callbacks", None)
    if callbacks is None:
        return
    if hasattr(callbacks, "_event_sink"):
        callbacks._event_sink = None
    if hasattr(callbacks, "_permission_handler"):
        callbacks._permission_handler = None


def _is_process_alive(process: Any) -> bool:
    """Best-effort liveness check for ACPAgentProcess and test doubles."""
    if process is None:
        return False
    if bool(getattr(process, "closed", False)):
        return False
    if bool(getattr(process, "is_closed", False)):
        return False
    has_proc_attr = hasattr(process, "process")
    has_conn_attr = hasattr(process, "connection")
    if has_proc_attr:
        proc = getattr(process, "process")
        if proc is not None:
            return getattr(proc, "returncode", None) is None
    if has_conn_attr:
        return getattr(process, "connection") is not None
    if has_proc_attr:
        return False
    return True


def _force_terminate_process_sync(process: Any) -> None:
    """Synchronously terminate a pooled ACP process whose owning loop cannot run."""
    _clear_process_callbacks(process)
    raw_process = getattr(process, "process", None)
    own_pgid = bool(getattr(process, "_own_process_group", False))
    if raw_process is not None:
        with contextlib.suppress(Exception):
            terminate_process_tree_sync(raw_process, assume_group_leader=own_pgid)
    if hasattr(process, "process"):
        with contextlib.suppress(Exception):
            process.process = None
    if hasattr(process, "connection"):
        with contextlib.suppress(Exception):
            process.connection = None
    if hasattr(process, "_own_process_group"):
        with contextlib.suppress(Exception):
            process._own_process_group = False


async def _safe_close_process(process: Any) -> None:
    _clear_process_callbacks(process)
    close = getattr(process, "close", None)
    if not callable(close):
        return
    with contextlib.suppress(Exception):
        result = close()
        if inspect.isawaitable(result):
            await result


def _is_real_loop(loop: Any) -> bool:
    return isinstance(loop, asyncio.AbstractEventLoop)


def _is_loop_closed(loop: Any) -> bool:
    is_closed = getattr(loop, "is_closed", None)
    if callable(is_closed):
        with contextlib.suppress(Exception):
            return bool(is_closed())
    return False


def _is_loop_running(loop: Any) -> bool:
    is_running = getattr(loop, "is_running", None)
    if callable(is_running):
        with contextlib.suppress(Exception):
            return bool(is_running())
    return False


def _running_loop_or_none() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


@dataclass
class PooledACPEntry:
    """Metadata and ownership state for one warm ACP process."""

    key: PoolKey
    process: Any
    loop: Any
    runtime_id: str
    cwd: str
    owner_key: str
    runtime_fingerprint: tuple[Any, ...]
    created_at: float
    last_used_at: float
    created_mono: float
    last_used_mono: float
    turns_served: int = 0
    busy: bool = False
    healthy: bool = True
    acp_session_id: str = ""


class ACPRuntimePool:
    """LRU + idle-TTL warm pool of loop-bound ``ACPAgentProcess`` instances."""

    def __init__(
        self,
        *,
        max_entries: int = 8,
        idle_ttl_seconds: float = 600.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.max_entries = max(1, int(max_entries))
        self.idle_ttl_seconds = max(0.0, float(idle_ttl_seconds))
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._entries: OrderedDict[PoolKey, PooledACPEntry] = OrderedDict()

    def _is_expired(self, entry: PooledACPEntry, now_mono: float) -> bool:
        return (now_mono - entry.last_used_mono) >= self.idle_ttl_seconds

    def _pop_stale_locked(self, now_mono: float) -> list[PooledACPEntry]:
        stale_keys = [
            key
            for key, entry in self._entries.items()
            if not entry.busy
            and (
                self._is_expired(entry, now_mono)
                or not entry.healthy
                or not _is_process_alive(entry.process)
            )
        ]
        return [self._entries.pop(key) for key in stale_keys]

    def _pop_lru_idle_locked(self, limit: int) -> list[PooledACPEntry]:
        evicted: list[PooledACPEntry] = []
        if len(self._entries) <= limit:
            return evicted
        for key in list(self._entries.keys()):
            if len(self._entries) <= limit:
                break
            entry = self._entries[key]
            if not entry.busy:
                evicted.append(self._entries.pop(key))
        return evicted

    async def _close_entries(
        self,
        entries: list[PooledACPEntry],
        current_loop: asyncio.AbstractEventLoop | None,
    ) -> None:
        for entry in entries:
            await self._close_one(entry.process, entry.loop, current_loop)

    async def _close_one(
        self,
        process: Any,
        owner_loop: Any,
        current_loop: asyncio.AbstractEventLoop | None,
    ) -> None:
        _clear_process_callbacks(process)
        if current_loop is not None and owner_loop is current_loop:
            await _safe_close_process(process)
            return
        if _is_real_loop(owner_loop) and not _is_loop_closed(owner_loop) and _is_loop_running(owner_loop):
            try:
                future = asyncio.run_coroutine_threadsafe(_safe_close_process(process), owner_loop)
                await asyncio.wait_for(asyncio.wrap_future(future), timeout=2.0)
            except Exception:
                await asyncio.to_thread(_force_terminate_process_sync, process)
            return
        await asyncio.to_thread(_force_terminate_process_sync, process)

    async def acquire(
        self,
        runtime: AgentRuntimeConfig,
        *,
        owner_key: str,
        cwd: str,
        loop: asyncio.AbstractEventLoop | None = None,
        factory: Callable[[], Any] | None = None,
    ) -> tuple[Any, bool]:
        """Return ``(process, reused)`` bound to ``loop``."""
        target_loop = loop if loop is not None else asyncio.get_running_loop()
        current_loop = _running_loop_or_none()
        norm_cwd = normalize_pool_cwd(cwd)
        norm_owner = str(owner_key or "").strip()
        key = make_pool_key(runtime.id, norm_cwd, norm_owner)
        fingerprint = _runtime_fingerprint(runtime)
        now_mono = self._clock()
        now_wall = time.time()

        to_close: list[PooledACPEntry] = []
        with self._lock:
            to_close.extend(self._pop_stale_locked(now_mono))
            existing = self._entries.get(key)
            if existing is not None:
                reusable = (
                    not existing.busy
                    and existing.loop is target_loop
                    and existing.healthy
                    and existing.runtime_fingerprint == fingerprint
                    and _is_process_alive(existing.process)
                    and not self._is_expired(existing, now_mono)
                )
                if reusable:
                    existing.busy = True
                    existing.last_used_mono = now_mono
                    existing.last_used_at = now_wall
                    self._entries.move_to_end(key)
                    reused_process = existing.process
                else:
                    reused_process = None
                    removed = self._entries.pop(key)
                    # Never close an in-flight process out from under its turn;
                    # its owner's release(..., process=...) closes it once done.
                    if not removed.busy:
                        to_close.append(removed)
            else:
                reused_process = None

        if reused_process is not None:
            if to_close:
                await self._close_entries(to_close, current_loop)
            return reused_process, True

        try:
            if factory is None:
                process: Any = ACPAgentProcess(runtime, cwd=norm_cwd)
            else:
                process = factory()
                if inspect.isawaitable(process):
                    process = await process
        except Exception:
            if to_close:
                await self._close_entries(to_close, current_loop)
            raise

        now_mono = self._clock()
        now_wall = time.time()
        entry = PooledACPEntry(
            key=key,
            process=process,
            loop=target_loop,
            runtime_id=key[0],
            cwd=key[1],
            owner_key=key[2],
            runtime_fingerprint=fingerprint,
            created_at=now_wall,
            last_used_at=now_wall,
            created_mono=now_mono,
            last_used_mono=now_mono,
            turns_served=0,
            busy=True,
            healthy=True,
            acp_session_id="",
        )
        with self._lock:
            existing_after = self._entries.get(key)
            if existing_after is not None:
                removed = self._entries.pop(key)
                if not removed.busy:
                    to_close.append(removed)
            to_close.extend(self._pop_lru_idle_locked(self.max_entries - 1))
            self._entries[key] = entry
            self._entries.move_to_end(key)

        if to_close:
            await self._close_entries(to_close, current_loop)
        return process, False

    async def release(
        self,
        key: PoolKey,
        *,
        healthy: bool = True,
        acp_session_id: str = "",
        process: Any = None,
    ) -> None:
        """Return a healthy process to idle state, or evict and close it."""
        norm_key = _normalize_key(key)
        current_loop = _running_loop_or_none()
        to_close: list[PooledACPEntry] = []
        displaced_process: Any = None

        with self._lock:
            entry = self._entries.get(norm_key)
            if entry is None or (process is not None and entry.process is not process):
                displaced_process = process
            elif healthy and entry.healthy and _is_process_alive(entry.process):
                _clear_process_callbacks(entry.process)
                entry.busy = False
                entry.healthy = True
                entry.last_used_mono = self._clock()
                entry.last_used_at = time.time()
                entry.turns_served += 1
                if acp_session_id:
                    entry.acp_session_id = str(acp_session_id)
                self._entries.move_to_end(norm_key)
                to_close.extend(self._pop_lru_idle_locked(self.max_entries))
            else:
                removed = self._entries.pop(norm_key)
                removed.busy = False
                removed.healthy = False
                to_close.append(removed)

        if displaced_process is not None:
            await self._close_one(displaced_process, current_loop, current_loop)
        if to_close:
            await self._close_entries(to_close, current_loop)

    async def evict(self, key: PoolKey) -> bool:
        """Remove and close one pooled entry if present."""
        norm_key = _normalize_key(key)
        current_loop = _running_loop_or_none()
        with self._lock:
            entry = self._entries.pop(norm_key, None)
        if entry is None:
            return False
        await self._close_entries([entry], current_loop)
        return True

    async def evict_owner(self, owner_key: str) -> int:
        """Remove and close every pooled entry belonging to ``owner_key``."""
        target = str(owner_key or "").strip()
        current_loop = _running_loop_or_none()
        with self._lock:
            matching_keys = [key for key, entry in self._entries.items() if entry.owner_key == target]
            removed = [self._entries.pop(key) for key in matching_keys]
        if removed:
            await self._close_entries(removed, current_loop)
        return len(removed)

    async def prune_idle(self) -> int:
        """Remove and close expired, unhealthy, or exited idle entries."""
        current_loop = _running_loop_or_none()
        now_mono = self._clock()
        with self._lock:
            removed = self._pop_stale_locked(now_mono)
        if removed:
            await self._close_entries(removed, current_loop)
        return len(removed)

    async def shutdown_all(self) -> int:
        """Drain and close all pooled entries safely per owning event loop."""
        current_loop = _running_loop_or_none()
        with self._lock:
            removed = list(self._entries.values())
            self._entries.clear()
        if removed:
            await self._close_entries(removed, current_loop)
        return len(removed)

    def _drain_sync(self) -> list[PooledACPEntry]:
        with self._lock:
            removed = list(self._entries.values())
            self._entries.clear()
        return removed

    def snapshot(self) -> list[dict[str, Any]]:
        """Return a JSON-safe list of warm runtime stats for inspection."""
        now_mono = self._clock()
        with self._lock:
            return [
                {
                    "runtime_id": entry.runtime_id,
                    "cwd": entry.cwd,
                    "owner_key": entry.owner_key,
                    "acp_session_id": entry.acp_session_id,
                    "created_at": entry.created_at,
                    "last_used_at": entry.last_used_at,
                    "idle_seconds": round(max(0.0, now_mono - entry.last_used_mono), 3),
                    "turns_served": entry.turns_served,
                    "busy": bool(entry.busy),
                    "alive": _is_process_alive(entry.process),
                    "loop_closed": _is_loop_closed(entry.loop),
                }
                for entry in self._entries.values()
            ]


_POOL_LOCK = threading.Lock()
_DEFAULT_POOL: ACPRuntimePool | None = None
_ATEXIT_REGISTERED = False


def get_acp_runtime_pool() -> ACPRuntimePool:
    """Return the process-wide ACP warm runtime pool singleton."""
    global _DEFAULT_POOL, _ATEXIT_REGISTERED
    with _POOL_LOCK:
        if _DEFAULT_POOL is None:
            _DEFAULT_POOL = ACPRuntimePool()
        if not _ATEXIT_REGISTERED:
            atexit.register(shutdown_acp_runtime_pool)
            _ATEXIT_REGISTERED = True
        return _DEFAULT_POOL


def shutdown_acp_runtime_pool() -> None:
    """Best-effort synchronous shutdown hook for the module singleton pool."""
    global _DEFAULT_POOL
    with _POOL_LOCK:
        pool = _DEFAULT_POOL
        _DEFAULT_POOL = None
    if pool is None:
        return
    entries = pool._drain_sync()
    if not entries:
        return
    current_loop = _running_loop_or_none()
    for entry in entries:
        _clear_process_callbacks(entry.process)
        owner_loop = entry.loop
        if current_loop is not None and owner_loop is current_loop:
            with contextlib.suppress(Exception):
                current_loop.create_task(_safe_close_process(entry.process))
            continue
        if _is_real_loop(owner_loop) and not _is_loop_closed(owner_loop) and _is_loop_running(owner_loop):
            try:
                future = asyncio.run_coroutine_threadsafe(_safe_close_process(entry.process), owner_loop)
                future.result(timeout=2.0)
            except Exception:
                _force_terminate_process_sync(entry.process)
            continue
        _force_terminate_process_sync(entry.process)

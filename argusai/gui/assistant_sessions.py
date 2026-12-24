"""Assistant GUI mixin slice split from assistant.py."""

from __future__ import annotations

import threading

from argusai.core.assistant.run_jobs import _atomic_write_text as _atomic_write_session_text

from .assistant_common import *

_AGENT_COMPLETION_WAKE_PROMPT = (
    "[系统事件 · 子 Agent 已结束（这不是用户发来的消息）]\n"
    "本会话委派的子 Agent 已全部结束。请阅读随后的结束通知，用一段简洁的中文向用户汇报："
    "每个子 Agent 得出了什么、目标是否达成、以及你建议的下一步。"
    "需要核实时可调用 `get_agent` / `list_agents`；"
    "不要声称这是用户发来的消息，也不要在未获用户确认的情况下执行有副作用的操作。"
)

_CONTEXT_MAX_MESSAGES = 2_000
_CONTEXT_MAX_MESSAGE_CHARS = 100_000
_CONTEXT_MAX_TOTAL_CHARS = 2_000_000
_CONTEXT_IMPORT_MAX_BYTES = 5 * 1024 * 1024
_SESSION_PERSIST_LOCK = threading.RLock()
_ASSISTANT_SESSIONS_LOCK_INIT = threading.Lock()
_SESSIONS_INDEX_FILENAME = ".sessions_index.v1"
_COMPACT_JSON_HISTORY_THRESHOLD = 200


def _is_hidden_confirmation_msg(message: dict[str, Any]) -> bool:
    if message.get("role") != "user":
        return False
    if message.get("ui_hidden") or message.get("hidden"):
        return True
    return str(message.get("source") or "").strip().lower() == "confirmation"


def _is_cron_trigger_msg(message: dict[str, Any]) -> bool:
    if message.get("role") != "user":
        return False
    if message.get("ui_hidden") or message.get("hidden"):
        return True
    if str(message.get("source") or "").strip().lower() == "cron":
        return True
    content = str(message.get("content") or "").strip()
    return content.lower().startswith("[cron:")


def _compute_session_display_name(data: dict[str, Any], fallback: str = "") -> str:
    raw = str(data.get("name") or "").strip()
    if raw not in _DEFAULT_ASSISTANT_SESSION_NAMES:
        return raw
    for msg in data.get("history") or []:
        if not isinstance(msg, dict):
            continue
        if msg.get("role") != "user" or msg.get("hidden") or msg.get("ui_hidden"):
            continue
        if _is_hidden_confirmation_msg(msg) or _is_cron_trigger_msg(msg):
            continue
        text = str(msg.get("content") or "").strip()
        if text:
            return text[:30] + ("..." if len(text) > 30 else "")
    return raw or fallback


def _build_session_list_base_row(session_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
    if session_id.startswith("cron-") or session_id.startswith("team-"):
        return None
    from argusai.core.agent_runtimes import normalize_session_runtime_binding

    binding = normalize_session_runtime_binding(data.get("runtime"))
    history = data.get("history") if isinstance(data.get("history"), list) else []
    visible_count = 0
    first_origin = ""
    found_first_origin = False
    for m in history:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        if m.get("hidden") or m.get("ui_hidden"):
            continue
        if role == "user" and not found_first_origin:
            first_origin = str(m.get("source") or "")
            found_first_origin = True
        if _is_hidden_confirmation_msg(m) or _is_cron_trigger_msg(m):
            continue
        visible_count += 1
    if visible_count <= 0:
        return None
    origin = "channel" if first_origin in {"channel", "channel_decision"} else "gui"
    session_type = (
        "channel"
        if origin == "channel"
        else (
            "local_agent"
            if binding.runtime_id not in {"", "native", "argusai-native"}
            else "native"
        )
    )
    return {
        "id": session_id,
        "name": _compute_session_display_name(data, session_id),
        "note": str(data.get("note") or ""),
        "msg_count": visible_count,
        "message_count": visible_count,
        "updated_at": data.get("updated_at", 0),
        "runtime_id": binding.runtime_id,
        "workspace_mode": binding.workspace_mode,
        "acp_system_prompt_mode": binding.acp_system_prompt_mode,
        "project_dir": binding.project_dir,
        "current_case_id": str(data.get("current_case_id") or ""),
        "origin": origin,
        "session_type": session_type,
    }


def _ensure_session_row_cache(owner: Any, sessions_dir: Path) -> dict[str, dict[str, Any]]:
    resolved_dir = str(sessions_dir.resolve())
    row_cache = getattr(owner, "_assistant_session_list_row_cache", None)
    cached_dir = getattr(owner, "_assistant_session_list_cache_dir", None)
    if isinstance(row_cache, dict) and cached_dir == resolved_dir:
        return row_cache

    loaded: dict[str, dict[str, Any]] = {}
    idx_path = sessions_dir / _SESSIONS_INDEX_FILENAME
    if idx_path.is_file():
        try:
            payload = json.loads(idx_path.read_text(encoding="utf-8"))
            entries = payload.get("entries") if isinstance(payload, dict) else None
            if isinstance(entries, dict):
                for sid, item in entries.items():
                    if not isinstance(sid, str) or not isinstance(item, dict):
                        continue
                    fk = item.get("file_key")
                    if (
                        isinstance(fk, (list, tuple))
                        and len(fk) == 2
                        and isinstance(fk[0], int)
                        and isinstance(fk[1], int)
                    ):
                        row = item.get("row")
                        loaded[sid] = {
                            "file_key": (int(fk[0]), int(fk[1])),
                            "raw_name": str(item.get("raw_name") or ""),
                            "note": str(item.get("note") or "")[:4000],
                            "row": dict(row) if isinstance(row, dict) else None,
                        }
        except Exception:
            loaded = {}
    try:
        owner._assistant_session_list_row_cache = loaded
        owner._assistant_session_list_cache_dir = resolved_dir
    except Exception:
        pass
    return loaded


def _persist_session_row_cache(sessions_dir: Path, row_cache: dict[str, dict[str, Any]]) -> None:
    idx_path = sessions_dir / _SESSIONS_INDEX_FILENAME
    serializable: dict[str, Any] = {}
    for sid, entry in row_cache.items():
        if not isinstance(sid, str) or not isinstance(entry, dict):
            continue
        fk = entry.get("file_key")
        if not isinstance(fk, (list, tuple)) or len(fk) != 2:
            continue
        serializable[sid] = {
            "file_key": [int(fk[0]), int(fk[1])],
            "raw_name": str(entry.get("raw_name") or ""),
            "note": str(entry.get("note") or "")[:4000],
            "row": entry.get("row") if isinstance(entry.get("row"), dict) else None,
        }
    try:
        _atomic_write_session_text(
            idx_path,
            json.dumps({"version": 1, "entries": serializable}, ensure_ascii=False, separators=(",", ":")),
        )
    except Exception:
        pass


def _read_child_agents_from_disk(
    sessions_dir: Path,
    session_id: str,
    *,
    include_closed: bool = False,
) -> list[dict[str, Any]]:
    """Read persisted child-Agent projections without loading the parent session."""
    try:
        agents_root = (sessions_dir / "_agents").resolve()
        agents_dir = (agents_root / session_id).resolve()
        if agents_dir.parent != agents_root or not agents_dir.is_dir():
            return []
    except OSError:
        return []
    from argusai.core.assistant.agent_threads import AgentThreadManager

    rows: list[dict[str, Any]] = []
    for path in agents_dir.glob("*.json"):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                continue
            raw.setdefault("agent_id", path.stem)
            if not include_closed and str(raw.get("status") or "") == "closed":
                continue
            rows.append(AgentThreadManager._projection(raw, include_detail=False))
        except (OSError, ValueError, json.JSONDecodeError):
            continue
    rows.sort(key=lambda item: float(item.get("updated_at") or 0), reverse=True)
    return rows


def _count_child_agents(
    sessions_dir: Path,
    session_id: str,
    runtime: Any = None,
) -> tuple[int, int]:
    """Return ``(running_agent_count, pending_agent_count)`` cheaply."""
    active_states = {"queued", "running", "closing"}
    agents: list[dict[str, Any]] = []
    manager = getattr(runtime, "_agent_thread_manager", None) if runtime is not None else None
    if manager is not None:
        try:
            listed = manager.list(include_closed=False)
            if isinstance(listed, dict) and isinstance(listed.get("agents"), list):
                agents = [item for item in listed["agents"] if isinstance(item, dict)]
        except Exception:
            agents = []
    else:
        try:
            agents_root = (sessions_dir / "_agents").resolve()
            agents_dir = (agents_root / session_id).resolve()
            if agents_dir.parent != agents_root or not agents_dir.is_dir():
                return 0, 0
        except OSError:
            return 0, 0
        for path in agents_dir.glob("*.json"):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and str(raw.get("status") or "") != "closed":
                    agents.append(raw)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
    running_count = 0
    pending_count = 0
    for item in agents:
        if str(item.get("status") or "") in active_states:
            running_count += 1
        pending = item.get("pending_confirmation")
        if isinstance(pending, dict) and (pending.get("pending_tools") or pending.get("pending_tool")):
            pending_count += 1
    return running_count, pending_count


def _serialize_session_json(data: dict[str, Any]) -> str:
    history = data.get("history")
    if isinstance(history, list) and len(history) >= _COMPACT_JSON_HISTORY_THRESHOLD:
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(data, ensure_ascii=False, indent=2)


class AssistantSessionsMixin:
    @property
    def _sessions_dir(self) -> Path:
        p = Path(self.settings_mgr.get().sessions_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p


    def _validate_session_id(self, session_id: str) -> str:
        sid = (session_id or "default").strip()
        if (
            not sid
            or len(sid) > 128
            or sid in {".", ".."}
            or any(ch not in _SESSION_ID_ALLOWED for ch in sid)
        ):
            raise ValueError("invalid session_id")
        return sid


    def _session_path(self, session_id: str) -> Path:
        safe_id = self._validate_session_id(session_id)
        base = self._sessions_dir.resolve()
        path = (base / f"{safe_id}.json").resolve()
        # Belt-and-braces containment check; ``_validate_session_id`` already
        # rejects path traversal but resolve() is the final word.
        if path.parent != base:
            raise ValueError("invalid session_id")
        return path


    def _assistant_runtime_binding(
        self,
        session_id: str,
        requested: dict[str, Any] | None = None,
    ):
        """Resolve stable runtime metadata for a new or existing session."""
        from argusai.core.agent_runtimes import (
            NATIVE_RUNTIME_ID,
            normalize_session_runtime_binding,
            preserve_session_project_dir,
            runtime_configs,
        )

        safe_id = self._validate_session_id(session_id)
        live = self._assistant_sessions.get(safe_id)
        if live is not None:
            current_binding = normalize_session_runtime_binding(
                getattr(live, "runtime_binding", None).to_dict()
                if getattr(live, "runtime_binding", None) is not None
                else None
            )
            requested_binding = normalize_session_runtime_binding(requested)
            binding = (
                current_binding
                if current_binding.locked or getattr(live, "history", [])
                else preserve_session_project_dir(current_binding, requested_binding)
            )
        else:
            data: dict[str, Any] = {}
            path = self._session_path(safe_id)
            if path.exists():
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
            binding = normalize_session_runtime_binding(data.get("runtime") or requested)
        known = {
            item.id: item
            for item in runtime_configs(self.settings_mgr.get().agent_runtimes)
        }
        runtime = known.get(binding.runtime_id)
        if runtime is None or not runtime.enabled:
            if binding.locked:
                raise ValueError(f"bound assistant runtime is unavailable: {binding.runtime_id}")
            binding = normalize_session_runtime_binding({"runtime_id": NATIVE_RUNTIME_ID})
        if binding.workspace_mode == "project":
            project = Path(binding.project_dir).expanduser()
            if not project.is_absolute() or not project.is_dir():
                raise ValueError("agent project directory must be an existing absolute directory")
        return binding


    def _save_session(
        self,
        path: Path,
        session: AssistantSession,
        name: str,
        *,
        persist_index: bool = True,
    ) -> None:
        """Persist one conversation. An empty ``name`` means "keep the old one".

        Callers that only touch runtime state (a model switch, a live-mode
        toggle) have no name to supply, and writing "" would erase the title the
        user gave the conversation.
        """
        # A scheduled wake and a stream checkpoint can save concurrently.
        # Serialize the whole read/merge/snapshot/write transaction, including
        # metadata edits, and let readers observe only complete JSON snapshots.
        with _SESSION_PERSIST_LOCK:
            sessions_dir = path.parent
            session_id = path.stem
            row_cache = _ensure_session_row_cache(self, sessions_dir)
            old_note = ""
            old_name = ""
            if path.exists():
                used_cached_meta = False
                try:
                    old_st = path.stat()
                    old_key = (int(old_st.st_mtime_ns), int(old_st.st_size))
                    cached = row_cache.get(session_id)
                    if (
                        isinstance(cached, dict)
                        and cached.get("file_key") == old_key
                        and "raw_name" in cached
                    ):
                        old_name = str(cached.get("raw_name") or "")
                        old_note = str(cached.get("note") or "")[:4000]
                        used_cached_meta = True
                except OSError:
                    used_cached_meta = False
                if not used_cached_meta:
                    try:
                        old = json.loads(path.read_text(encoding="utf-8"))
                        old_note = str(old.get("note") or "")[:4000]
                        old_name = str(old.get("name") or "")
                    except Exception:
                        old_note = ""
                        old_name = ""
            data = session.to_dict()
            final_name = str(name or "") or old_name
            data["name"] = final_name
            if old_note:
                data["note"] = old_note
            data["updated_at"] = time.time()
            _atomic_write_session_text(path, _serialize_session_json(data))
            try:
                new_st = path.stat()
                new_key = (int(new_st.st_mtime_ns), int(new_st.st_size))
                if session_id.startswith("cron-") or session_id.startswith("team-"):
                    row_cache.pop(session_id, None)
                else:
                    row_cache[session_id] = {
                        "file_key": new_key,
                        "raw_name": final_name,
                        "note": old_note,
                        "row": _build_session_list_base_row(session_id, data),
                    }
                    if persist_index:
                        _persist_session_row_cache(sessions_dir, row_cache)
            except Exception:
                pass


    def _looks_like_hidden_confirmation(self, message: dict[str, Any]) -> bool:
        """Hide tool-confirm replies via typed attributes only."""
        return _is_hidden_confirmation_msg(message)

    def _looks_like_cron_trigger(self, message: dict[str, Any]) -> bool:
        """Scheduler-injected user prompts — typed via ``source`` / ``ui_hidden``."""
        return _is_cron_trigger_msg(message)

    def _apply_session_auto_approve_policy(self, session: Any, settings: Any = None) -> None:
        """Seed a new/legacy conversation once; keep its persisted preference."""
        try:
            from argusai.core.assistant.tool_policy import apply_settings_tool_always_allow

            settings = settings if settings is not None else self.settings_mgr.get()
            apply_settings_tool_always_allow(session, settings)
            if not getattr(session, "_auto_approve_policy_initialized", False):
                if bool(getattr(settings, "assistant_auto_approve", False)):
                    session.apply_user_auto_approve_mode(True)
                else:
                    # Legacy snapshots may have per-tool grants but no mode
                    # field. Seeding a false default must not revoke them.
                    session._auto_approve_policy_initialized = True
        except Exception:
            pass

    def _ensure_sessions_lock(self) -> threading.RLock:
        lock = getattr(self, "_assistant_sessions_lock", None)
        if lock is None:
            with _ASSISTANT_SESSIONS_LOCK_INIT:
                lock = getattr(self, "_assistant_sessions_lock", None)
                if lock is None:
                    lock = threading.RLock()
                    setattr(self, "_assistant_sessions_lock", lock)
        return lock

    def _ensure_session(self, session_id: str) -> AssistantSession:
        """Return the in-memory session for ``session_id``, creating it if missing.

        Used by the auto-allow toggles: they must not depend on whether a
        chat has been started yet, so we lazily build a session (with a
        provider if AI is configured) and stash it.
        """
        with self._ensure_sessions_lock():
            session = self._assistant_sessions.get(session_id)
            if session:
                return session
            allow_web_search = self._default_assistant_web_search()
            registry = build_tool_registry(self, session_id, allow_web_search=allow_web_search)
            provider = None
            try:
                app_settings = self.settings_mgr.get()
                if app_settings.ai_enabled and app_settings.ai_endpoints:
                    from argusai.core.ai import create_provider
                    provider = create_provider(endpoints=app_settings.ai_endpoints)
            except Exception:
                pass
            session_path = self._session_path(session_id)
            if session_path.exists():
                try:
                    data = json.loads(session_path.read_text(encoding="utf-8"))
                    session = AssistantSession.from_dict(data, registry, provider, kb=self.kb)
                except Exception:
                    # A malformed legacy snapshot must not prevent the engagement
                    # / auto-allow controls from being used, but never overwrite a
                    # readable session with an empty one just because it exists.
                    session = AssistantSession(registry=registry, ai_provider=provider, kb=self.kb)
                    session.allow_web_search = allow_web_search
            else:
                session = AssistantSession(registry=registry, ai_provider=provider, kb=self.kb)
                session.allow_web_search = allow_web_search
            self._apply_session_auto_approve_policy(session)
            self._assistant_sessions[session_id] = session
        try:
            from argusai.core.tools.sandbox_code import _ensure_workspace_codebase_scope

            _ensure_workspace_codebase_scope(
                self,
                {"_session_id": session_id, "_session": session},
            )
        except Exception:
            pass
        return session

    def list_assistant_agents(self, session_id: str, include_closed: bool = False) -> dict[str, Any]:
        """List durable child-Agent threads owned by one assistant session."""
        try:
            safe_id = self._validate_session_id(session_id)
            live = self._assistant_sessions.get(safe_id)
            if live is not None:
                from argusai.core.assistant.agent_threads import get_agent_thread_manager

                return get_agent_thread_manager(live).list(
                    include_closed=bool(include_closed),
                )
            return {
                "ok": True,
                "agents": _read_child_agents_from_disk(
                    self._sessions_dir,
                    safe_id,
                    include_closed=bool(include_closed),
                ),
            }
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc), "agents": []}

    def get_assistant_agent(self, session_id: str, agent_id: str) -> dict[str, Any]:
        """Read one child-Agent lifecycle and visible transcript."""
        try:
            safe_id = self._validate_session_id(session_id)
            from argusai.core.assistant.agent_threads import get_agent_thread_manager

            return get_agent_thread_manager(self._ensure_session(safe_id)).get(
                str(agent_id or ""),
                include_detail=True,
            )
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def confirm_assistant_agent_action(
        self,
        session_id: str,
        agent_id: str,
        confirmation: dict[str, Any],
    ) -> dict[str, Any]:
        """Resolve a child-Agent tool request through the parent session UI."""
        try:
            safe_id = self._validate_session_id(session_id)
            from argusai.core.assistant.agent_threads import get_agent_thread_manager

            return get_agent_thread_manager(self._ensure_session(safe_id)).confirm(
                str(agent_id or ""),
                confirmation if isinstance(confirmation, dict) else {},
            )
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def close_assistant_agent(self, session_id: str, agent_id: str) -> dict[str, Any]:
        """Cancel and permanently close one child-Agent thread."""
        try:
            safe_id = self._validate_session_id(session_id)
            from argusai.core.assistant.agent_threads import get_agent_thread_manager

            return get_agent_thread_manager(self._ensure_session(safe_id)).close(str(agent_id or ""))
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def delete_assistant_agent(self, session_id: str, agent_id: str) -> dict[str, Any]:
        """Permanently delete one non-running child-Agent thread."""
        try:
            safe_id = self._validate_session_id(session_id)
            from argusai.core.assistant.agent_threads import get_agent_thread_manager

            return get_agent_thread_manager(self._ensure_session(safe_id)).remove(str(agent_id or ""))
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def pause_assistant_agent(self, session_id: str, agent_id: str) -> dict[str, Any]:
        """Pause one running child Agent at its next safe boundary."""
        try:
            safe_id = self._validate_session_id(session_id)
            from argusai.core.assistant.agent_threads import get_agent_thread_manager

            return get_agent_thread_manager(self._ensure_session(safe_id)).pause(str(agent_id or ""))
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def resume_assistant_agent(self, session_id: str, agent_id: str, message: str = "") -> dict[str, Any]:
        """Resume one paused child Agent, optionally with a steering message."""
        try:
            safe_id = self._validate_session_id(session_id)
            from argusai.core.assistant.agent_threads import get_agent_thread_manager

            return get_agent_thread_manager(self._ensure_session(safe_id)).send_input(
                str(agent_id or ""),
                str(message or "Continue"),
                resume=True,
            )
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def send_assistant_agent_input(self, session_id: str, agent_id: str, message: str = "") -> dict[str, Any]:
        """Interject: queue a steering message for a running child Agent."""
        try:
            safe_id = self._validate_session_id(session_id)
            from argusai.core.assistant.agent_threads import get_agent_thread_manager

            return get_agent_thread_manager(self._ensure_session(safe_id)).send_input(
                str(agent_id or ""),
                str(message or ""),
            )
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def _agent_wake_block_reason(self, session_id: str) -> str:
        """Typed reason a finished-child wake must not start a parent turn.

        Every branch here is a hard guard, not a heuristic: an unattended turn
        may only start on a genuinely idle session that is not waiting on the
        user for anything. Deliberately reads the live session instead of
        ``_ensure_session`` — a closed session must stay closed.
        """
        session = self._assistant_sessions.get(session_id)
        if session is None:
            return "session_closed"
        try:
            settings = self.settings_mgr.get()
            from argusai.core.agent_runtimes import NATIVE_RUNTIME_ID, runtime_configs

            runtime_id = str(
                getattr(getattr(session, "runtime_binding", None), "runtime_id", "")
                or NATIVE_RUNTIME_ID
            )
            if runtime_id == NATIVE_RUNTIME_ID:
                if not (
                    getattr(settings, "ai_enabled", False)
                    and getattr(settings, "ai_endpoints", None)
                ):
                    return "ai_disabled"
            elif not any(
                item.id == runtime_id and item.enabled and item.backend == "acp"
                for item in runtime_configs(settings.agent_runtimes)
            ):
                return "runtime_unavailable"
        except Exception:
            return "runtime_unavailable"
        lock = getattr(self, "_assistant_run_lock", None)
        running = getattr(self, "_assistant_running_sessions", set())
        if lock is None:
            busy = session_id in running
        else:
            with lock:
                busy = session_id in running
        if busy:
            return "running_target"
        for stream in list(getattr(self, "_assistant_streams", {}).values()):
            if not stream.get("done") and stream.get("session_id") == session_id:
                return "running_target"
        if getattr(session, "_pending", None):
            return "pending_confirmation"
        if bool(getattr(session, "_user_decision_requested", False)):
            return "pending_user_decision"
        if getattr(session, "todos", None) and not bool(getattr(session, "_todos_plan_approved", True)):
            return "pending_user_decision"
        if bool(getattr(session, "_cancel_requested", False)):
            return "cancelled_by_user"
        if bool(getattr(session, "_pause_after_current_response", False)):
            return "paused_by_user"
        return ""

    def _wake_assistant_after_agent_completion(
        self,
        session_id: str,
        *,
        agent_ids: Any = (),
    ) -> dict[str, Any]:
        """Run one parent turn so the Agent can report finished child Agents.

        Called from ``AgentThreadManager``'s debounce timer thread, which is the
        hop off the child executor thread. ``_start_assistant_stream`` owns its
        own worker thread plus the per-session run lock, so this returns
        immediately and a second wake for the same batch is rejected as
        ``running_target`` rather than starting a duplicate turn.

        The woken turn is an ordinary turn: same tool-confirmation gating, no
        inherited child approvals, no automatic todo-plan approval.
        """
        ids = [str(item or "") for item in (agent_ids or ()) if str(item or "")]
        try:
            sid = self._validate_session_id(session_id)
        except ValueError:
            return {"ok": False, "error": "invalid session_id"}
        # A standing-team lead session is a container, not a chat anyone reads —
        # its members surface in the Team panel. Never spend an AI turn making
        # the lead "report" finished members.
        if sid.startswith("team-"):
            return {"ok": False, "skipped": True, "reason": "team_lead_no_operator"}
        reason = self._agent_wake_block_reason(sid)
        if reason:
            debug_log(f"agent_completion_wake_skipped session_id={sid} reason={reason}")
            return {"ok": False, "skipped": True, "reason": reason}
        started = self._start_assistant_stream({
            "session_id": sid,
            "message": _AGENT_COMPLETION_WAKE_PROMPT,
            "page": "assistant",
            "hide_user_message": True,
            "message_source": "agent_completion",
            "message_source_ref": ids[0] if ids else "",
            "thinking_enabled": False,
        })
        if not started.get("ok"):
            debug_log(
                f"agent_completion_wake_failed session_id={sid} error={started.get('error')}"
            )
            return started
        debug_log(f"agent_completion_wake_started session_id={sid} agents={len(ids)}")
        try:
            self._notify_assistant_session_updated(
                sid,
                reason="agent_completion",
                source_ref=ids[0] if ids else "",
            )
        except Exception:
            pass
        return started


    def _default_assistant_web_search(self) -> bool:
        try:
            return bool(getattr(self.settings_mgr.get(), "assistant_enable_web_search", True))
        except Exception:
            return True


    def _refresh_session_registry(self, session_id: str, session: AssistantSession) -> None:
        """Rebuild registry when per-session tool availability changes."""
        approved = set(session.auto_approve_tools())
        session.registry = build_tool_registry(self, session_id, allow_web_search=session.allow_web_search)
        session._register_session_tools()
        session._catalog = session.registry.catalog()
        session._auto_approve_tools = {name for name in approved if name in session.registry._tools}


    def list_assistant_sessions(self) -> list[dict[str, Any]]:
        debug_log("list_assistant_sessions")
        sessions: list[dict[str, Any]] = []
        sessions_dir = self._sessions_dir
        file_entries: list[tuple[Path, Any]] = []
        for path in sessions_dir.glob("*.json"):
            try:
                file_entries.append((path, path.stat()))
            except OSError:
                continue
        file_entries.sort(key=lambda item: -item[1].st_mtime)

        with _SESSION_PERSIST_LOCK:
            row_cache = _ensure_session_row_cache(self, sessions_dir)
            seen_ids: set[str] = set()
            index_dirty = False

            for f, stat in file_entries:
                session_id = f.stem
                seen_ids.add(session_id)
                # Cron-owned per-run and dedicated conversations are navigated from
                # Scheduled tasks -> Run history. Keep them out of every ordinary
                # assistant/session picker while preserving direct get/open by id.
                if session_id.startswith("cron-") or session_id.startswith("team-"):
                    if row_cache.pop(session_id, None) is not None:
                        index_dirty = True
                    continue
                file_key = (int(stat.st_mtime_ns), int(stat.st_size))
                cached = row_cache.get(session_id)
                base_row: dict[str, Any] | None
                if isinstance(cached, dict) and cached.get("file_key") == file_key:
                    cached_row = cached.get("row")
                    base_row = dict(cached_row) if isinstance(cached_row, dict) else None
                else:
                    try:
                        data = json.loads(f.read_text(encoding="utf-8"))
                        base_row = _build_session_list_base_row(session_id, data)
                        if base_row is not None:
                            base_row["name"] = self._assistant_session_display_name(data, session_id)
                        row_cache[session_id] = {
                            "file_key": file_key,
                            "raw_name": str(data.get("name") or ""),
                            "note": str(data.get("note") or "")[:4000],
                            "row": dict(base_row) if isinstance(base_row, dict) else None,
                        }
                        index_dirty = True
                    except Exception:
                        if row_cache.pop(session_id, None) is not None:
                            index_dirty = True
                        continue
                if base_row is None:
                    continue
                if base_row.get("origin") not in {"gui", "channel"}:
                    base_row["origin"] = "gui"
                if base_row.get("session_type") not in {
                    "native",
                    "local_agent",
                    "channel",
                }:
                    base_row["session_type"] = (
                        "channel"
                        if base_row.get("origin") == "channel"
                        else (
                            "local_agent"
                            if str(base_row.get("runtime_id") or "") not in {
                                "",
                                "native",
                                "argusai-native",
                            }
                            else "native"
                        )
                    )

                runtime = self._assistant_sessions.get(session_id)
                pending_count = 0
                if runtime is not None:
                    try:
                        projection = runtime.pending_confirmation_projection()
                        pending_count = len(projection.get("pending_tools") or [])
                        if not pending_count and projection.get("pending_tool"):
                            pending_count = 1
                    except Exception:
                        pending_count = 0
                is_running = False
                try:
                    with self._assistant_run_lock:
                        is_running = session_id in self._assistant_running_sessions
                except Exception:
                    pass
                if not is_running:
                    try:
                        is_running = any(
                            stream.get("session_id") == session_id and not stream.get("done")
                            for stream in self._assistant_streams.values()
                        )
                    except Exception:
                        pass
                running_agent_count, pending_agent_count = _count_child_agents(
                    sessions_dir,
                    session_id,
                    runtime,
                )
                sessions.append({
                    **base_row,
                    "is_running": bool(is_running),
                    "pending_count": pending_count,
                    "running_agent_count": running_agent_count,
                    "pending_agent_count": pending_agent_count,
                    "has_sandbox": (sessions_dir / f"{session_id}.sandbox").is_dir(),
                })

            stale_ids = set(row_cache) - seen_ids
            for cached_id in stale_ids:
                row_cache.pop(cached_id, None)
                index_dirty = True
            if index_dirty:
                _persist_session_row_cache(sessions_dir, row_cache)
        return sessions


    def _drop_session_runtime(self, session_id: str) -> None:
        """Cancel and forget an in-memory assistant session."""
        acp_turn = getattr(self, "_active_acp_turns", {}).pop(session_id, None)
        if acp_turn is not None:
            try:
                acp_turn.request_cancel()
            except Exception:
                pass
        session = self._assistant_sessions.pop(session_id, None)
        if session is not None:
            try:
                manager = getattr(session, "_agent_thread_manager", None)
                if manager is not None:
                    manager.shutdown()
                session.cancel()
            except Exception:
                pass
        try:
            with self._assistant_run_lock:
                self._assistant_running_sessions.discard(session_id)
        except Exception:
            pass
        try:
            self._assistant_streams.pop(session_id, None)
        except Exception:
            pass


    def _remove_session_storage(self, session_id: str) -> dict[str, bool]:
        from argusai.core.workspace.session_sandbox import remove_session_storage

        return remove_session_storage(self._sessions_dir, session_id)


    def _collect_session_ids_on_disk(self) -> set[str]:
        ids: set[str] = set()
        base = self._sessions_dir.resolve()
        for path in base.glob("*.json"):
            try:
                ids.add(self._validate_session_id(path.stem))
            except ValueError:
                continue
        for path in base.glob("*.sandbox"):
            if not path.is_dir():
                continue
            stem = path.name.removesuffix(".sandbox") if path.name.endswith(".sandbox") else path.stem
            try:
                ids.add(self._validate_session_id(stem))
            except ValueError:
                shutil.rmtree(path, ignore_errors=True)
        return ids


    def delete_assistant_session(self, session_id: str) -> dict[str, Any]:
        try:
            session_id = self._validate_session_id(session_id)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        self._drop_session_runtime(session_id)
        unbound_identities = 0
        try:
            unbound_identities = self._channels_store().unbind_session(session_id)
        except Exception:
            pass
        removed = self._remove_session_storage(session_id)
        with _SESSION_PERSIST_LOCK:
            sessions_dir = self._sessions_dir
            row_cache = _ensure_session_row_cache(self, sessions_dir)
            if row_cache.pop(session_id, None) is not None:
                _persist_session_row_cache(sessions_dir, row_cache)
        return {
            "ok": True,
            "session_id": session_id,
            "removed": removed,
            "unbound_channel_identities": unbound_identities,
        }


    def clear_all_assistant_sessions(self) -> dict[str, Any]:
        """Delete every persisted assistant session JSON and sandbox directory."""
        ids = self._collect_session_ids_on_disk()
        deleted: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for sid in sorted(ids):
            try:
                self._drop_session_runtime(sid)
                unbound_identities = 0
                try:
                    unbound_identities = self._channels_store().unbind_session(sid)
                except Exception:
                    pass
                removed = self._remove_session_storage(sid)
                deleted.append({
                    "session_id": sid,
                    "unbound_channel_identities": unbound_identities,
                    **removed,
                })
            except Exception as e:
                errors.append({"session_id": sid, "error": str(e)})
        if not errors:
            with _SESSION_PERSIST_LOCK:
                sessions_dir = self._sessions_dir
                row_cache = _ensure_session_row_cache(self, sessions_dir)
                if row_cache:
                    row_cache.clear()
                    _persist_session_row_cache(sessions_dir, row_cache)
        return {
            "ok": not errors,
            "deleted_count": len(deleted),
            "deleted": deleted,
            "errors": errors,
        }


    def rename_assistant_session(self, session_id: str, name: str) -> dict[str, Any]:
        return self.update_assistant_session(session_id, {"name": name})


    def update_assistant_session(self, session_id: str, patch: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            session_id = self._validate_session_id(session_id)
            p = self._session_path(session_id)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        if not p.exists():
            return {"ok": False, "error": "session not found"}
        try:
            with _SESSION_PERSIST_LOCK:
                data = json.loads(p.read_text(encoding="utf-8"))
                patch = patch or {}
                if "name" in patch:
                    name = str(patch.get("name") or "").strip()
                    data["name"] = name[:120]
                if "note" in patch:
                    note = str(patch.get("note") or "").strip()
                    data["note"] = note[:4000]
                data["updated_at"] = time.time()
                _atomic_write_session_text(p, _serialize_session_json(data))
                try:
                    row_cache = _ensure_session_row_cache(self, p.parent)
                    new_st = p.stat()
                    base_row = _build_session_list_base_row(session_id, data)
                    if base_row is not None:
                        base_row["name"] = self._assistant_session_display_name(data, session_id)
                    row_cache[session_id] = {
                        "file_key": (int(new_st.st_mtime_ns), int(new_st.st_size)),
                        "raw_name": str(data.get("name") or ""),
                        "note": str(data.get("note") or "")[:4000],
                        "row": base_row,
                    }
                    _persist_session_row_cache(p.parent, row_cache)
                except Exception:
                    pass
            return {
                "ok": True,
                "session": {
                    "id": session_id,
                    "name": self._assistant_session_display_name(data, session_id),
                    "note": str(data.get("note") or ""),
                    "updated_at": data.get("updated_at", 0),
                },
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}


    def _normalize_assistant_context_messages(self, raw: Any) -> list[dict[str, str]]:
        if not isinstance(raw, list):
            raise ValueError("context messages must be a list")
        if len(raw) > _CONTEXT_MAX_MESSAGES:
            raise ValueError(f"context has too many messages (maximum {_CONTEXT_MAX_MESSAGES})")
        messages: list[dict[str, str]] = []
        total_chars = 0
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError("each context message must be an object")
            role = str(item.get("role") or "").strip().lower()
            if role == "agent":
                role = "assistant"
            if role not in {"user", "assistant"}:
                raise ValueError("context message role must be user or assistant")
            content = str(item.get("content") or item.get("text") or "").strip()
            if not content:
                continue
            if len(content) > _CONTEXT_MAX_MESSAGE_CHARS:
                raise ValueError(
                    f"one context message is too long (maximum {_CONTEXT_MAX_MESSAGE_CHARS} characters)"
                )
            total_chars += len(content)
            if total_chars > _CONTEXT_MAX_TOTAL_CHARS:
                raise ValueError(
                    f"context is too large (maximum {_CONTEXT_MAX_TOTAL_CHARS} characters)"
                )
            messages.append({"role": role, "content": content})
        return messages


    def _assistant_context_messages_from_history(self, history: Any) -> list[dict[str, str]]:
        visible: list[dict[str, str]] = []
        for message in history if isinstance(history, list) else []:
            if not isinstance(message, dict):
                continue
            if message.get("role") not in {"user", "assistant"}:
                continue
            if message.get("hidden") or message.get("ui_hidden"):
                continue
            if self._looks_like_hidden_confirmation(message) or self._looks_like_cron_trigger(message):
                continue
            content = str(message.get("content") or "").strip()
            if content:
                visible.append({"role": str(message["role"]), "content": content})
        return self._normalize_assistant_context_messages(visible)


    def _assistant_context_is_busy(self, session_id: str) -> bool:
        try:
            with self._assistant_run_lock:
                if session_id in self._assistant_running_sessions:
                    return True
        except Exception:
            pass
        return any(
            stream.get("session_id") == session_id and not stream.get("done")
            for stream in list(getattr(self, "_assistant_streams", {}).values())
        )


    def get_assistant_context(self, session_id: str) -> dict[str, Any]:
        """Return the editable, model-visible conversation as role/content messages."""
        try:
            session_id = self._validate_session_id(session_id)
            path = self._session_path(session_id)
            if not path.exists():
                return {"ok": False, "error": "session not found", "messages": []}
            data = json.loads(path.read_text(encoding="utf-8"))
            live = self._assistant_sessions.get(session_id)
            history = (
                [message.to_dict() for message in live.history]
                if live is not None
                else data.get("history") or []
            )
            messages = self._assistant_context_messages_from_history(history)
            rich_count = sum(
                1
                for message in history
                if isinstance(message, dict)
                and message.get("role") in {"user", "assistant", "tool"}
                and any(
                    message.get(key)
                    for key in (
                        "attachments", "voice", "selection_reference", "blocks",
                        "tool_calls", "tool_call_id", "provider_content",
                    )
                )
            )
            return {
                "ok": True,
                "session_id": session_id,
                "messages": messages,
                "message_count": len(messages),
                "rich_message_count": rich_count,
                "busy": self._assistant_context_is_busy(session_id),
            }
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": str(exc), "messages": []}


    def save_assistant_context(self, session_id: str, messages: Any) -> dict[str, Any]:
        """Replace the model-visible conversation with a reviewed dialogue."""
        try:
            session_id = self._validate_session_id(session_id)
            path = self._session_path(session_id)
            if not path.exists():
                return {"ok": False, "error": "session not found"}
            if self._assistant_context_is_busy(session_id):
                return {"ok": False, "error": "session is running; stop it before editing context"}
            normalized = self._normalize_assistant_context_messages(messages)
            stored = json.loads(path.read_text(encoding="utf-8"))
            session = self._ensure_session(session_id)
            if getattr(session, "_pending", None):
                return {"ok": False, "error": "resolve the pending confirmation before editing context"}
            from argusai.core.assistant import ChatMessage

            now = time.time()
            session.history = [
                ChatMessage(
                    role=message["role"],
                    content=message["content"],
                    timestamp=now + (index / 1000),
                )
                for index, message in enumerate(normalized)
            ]
            # Wake markers refer to positions in the replaced transcript.
            # Keep other audit events, but never attach an old scheduled wake
            # to newly authored dialogue that merely has the same length.
            session.events = [
                event for event in session.events
                if event.get("kind") != "cron_wakeup"
            ]
            # Summaries and context-size snapshots were derived from the old
            # transcript and must never survive a manual rewrite.
            session.memory_summary = ""
            session.memory_index = []
            session._memory_fingerprint = None
            reset_compaction = getattr(session, "_reset_compaction_state", None)
            if callable(reset_compaction):
                reset_compaction()
            session.last_prompt_tokens_est = 0
            session.last_prompt_bytes = 0
            session.last_prompt_history_bytes = 0
            session.acp_context_used = 0
            # Rewriting the transcript must also invalidate any remote ACP
            # session handle; otherwise a runtime with `session/load` would
            # silently keep replaying the pre-edit conversation.
            binding = getattr(session, "runtime_binding", None)
            if binding is not None and (binding.acp_session_id or binding.acp_host_context):
                from dataclasses import replace

                session.runtime_binding = replace(
                    binding,
                    acp_session_id="",
                    acp_host_context={},
                )
            self._save_session(
                path,
                session,
                str(stored.get("name") or ""),
            )
            try:
                self._notify_assistant_session_updated(session_id, reason="context_edited")
            except Exception:
                pass
            return {
                "ok": True,
                "session_id": session_id,
                "messages": normalized,
                "message_count": len(normalized),
            }
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": str(exc)}


    def _parse_assistant_context_markdown(self, raw: str) -> list[dict[str, str]]:
        import re

        heading = re.compile(
            r"(?im)^#{1,6}\s*(user|assistant|agent|用户|助手)\s*$"
        )
        matches = list(heading.finditer(raw))
        if not matches:
            return self._normalize_assistant_context_messages(
                [{"role": "user", "content": raw}]
            )
        messages: list[dict[str, str]] = []
        for index, match in enumerate(matches):
            label = match.group(1).lower()
            role = "user" if label in {"user", "用户"} else "assistant"
            end = matches[index + 1].start() if index + 1 < len(matches) else len(raw)
            content = raw[match.end():end].strip()
            if content:
                messages.append({"role": role, "content": content})
        return self._normalize_assistant_context_messages(messages)


    def import_assistant_context(self, session_id: str) -> dict[str, Any]:
        """Read a user-selected conversation context for review in the editor."""
        try:
            session_id = self._validate_session_id(session_id)
            if not self._session_path(session_id).exists():
                return {"ok": False, "error": "session not found"}
            picker = getattr(self, "_pick_open_file", None)
            if not callable(picker):
                return {"ok": False, "error": "file picker is unavailable"}
            picked = picker(
                file_types=(
                    "Context files (*.md;*.markdown;*.txt;*.json)",
                    "All files (*.*)",
                ),
            )
            if not picked.get("ok"):
                return picked
            source = Path(str(picked.get("path") or "")).resolve()
            if not source.is_file():
                return {"ok": False, "error": f"not a file: {source}"}
            if source.stat().st_size > _CONTEXT_IMPORT_MAX_BYTES:
                return {"ok": False, "error": "context file is too large (maximum 5 MB)"}
            raw = source.read_text(encoding="utf-8-sig")
            if source.suffix.lower() == ".json":
                payload = json.loads(raw)
                if isinstance(payload, dict) and isinstance(payload.get("messages"), list):
                    payload = payload["messages"]
                elif isinstance(payload, dict) and payload.get("context_notes"):
                    payload = [{"role": "user", "content": payload["context_notes"]}]
                messages = self._normalize_assistant_context_messages(payload)
            else:
                messages = self._parse_assistant_context_markdown(raw)
            return {
                "ok": True,
                "session_id": session_id,
                "messages": messages,
                "message_count": len(messages),
                "source": str(source),
            }
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": str(exc)}


    def export_assistant_context(self, session_id: str, messages: Any = None) -> dict[str, Any]:
        """Export a reviewed conversation context as portable JSON or Markdown."""
        try:
            session_id = self._validate_session_id(session_id)
            path = self._session_path(session_id)
            if not path.exists():
                return {"ok": False, "error": "session not found"}
            if messages is None:
                current = self.get_assistant_context(session_id)
                if not current.get("ok"):
                    return current
                normalized = self._normalize_assistant_context_messages(current.get("messages"))
            else:
                normalized = self._normalize_assistant_context_messages(messages)
            picker = getattr(self, "_pick_save_file", None)
            if not callable(picker):
                return {"ok": False, "error": "file picker is unavailable"}
            picked = picker(save_filename=f"ArgusAI-context-{session_id[:32]}.json")
            if not picked.get("ok"):
                return picked
            target = Path(str(picked.get("path") or "")).expanduser()
            if target.suffix.lower() in {".md", ".markdown", ".txt"}:
                chunks = ["# ArgusAI Conversation Context"]
                for message in normalized:
                    label = "User" if message["role"] == "user" else "Assistant"
                    chunks.extend(["", f"## {label}", "", message["content"]])
                target.write_text("\n".join(chunks).rstrip() + "\n", encoding="utf-8")
            else:
                payload = {
                    "format": "argusai-conversation-context",
                    "version": 1,
                    "messages": normalized,
                }
                target.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            return {
                "ok": True,
                "path": str(target),
                "message_count": len(normalized),
            }
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": str(exc)}


    def _assistant_session_display_name(self, data: dict[str, Any], fallback: str = "") -> str:
        """Return a useful display name without mutating the session file."""
        raw = str(data.get("name") or "").strip()
        if raw not in _DEFAULT_ASSISTANT_SESSION_NAMES:
            return raw
        for msg in data.get("history") or []:
            if msg.get("role") != "user" or msg.get("hidden") or msg.get("ui_hidden"):
                continue
            if self._looks_like_hidden_confirmation(msg) or self._looks_like_cron_trigger(msg):
                continue
            text = str(msg.get("content") or "").strip()
            if text:
                return text[:30] + ("..." if len(text) > 30 else "")
        return raw or fallback


    def get_assistant_history(self, session_id: str) -> dict[str, Any]:
        try:
            session_id = self._validate_session_id(session_id)
            p = self._session_path(session_id)
        except ValueError as e:
            return {"ok": False, "error": str(e), "history": []}
        debug_log(f"get_assistant_history session_id={session_id}")
        if not p.exists():
            return {"ok": True, "session_id": session_id, "history": []}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            from argusai.core.agent_runtimes import normalize_session_runtime_binding

            binding = normalize_session_runtime_binding(data.get("runtime"))
            history = [
                m for m in (data.get("history") or [])
                if m.get("role") in ("user", "assistant")
                and not m.get("hidden")
                and not m.get("ui_hidden")
                and not self._looks_like_hidden_confirmation(m)
                and not self._looks_like_cron_trigger(m)
            ]
            return {
                "ok": True,
                "session_id": session_id,
                "name": self._assistant_session_display_name(data, session_id),
                "note": str(data.get("note") or ""),
                "runtime": binding.to_dict(),
                "history": history,
            }
        except Exception as e:
            return {"ok": False, "error": str(e), "history": []}


    def _session_prompt_context(
        self,
        session: Any = None,
        stored: dict[str, Any] | None = None,
    ) -> dict[str, int]:
        """Current context fill + active model window for the composer ring."""
        runtime_id = ""
        if session is not None:
            runtime_id = str(getattr(getattr(session, "runtime_binding", None), "runtime_id", "") or "")
        elif isinstance(stored, dict):
            raw_rt = stored.get("runtime")
            if isinstance(raw_rt, dict):
                runtime_id = str(raw_rt.get("runtime_id") or "")
        is_acp = bool(runtime_id) and runtime_id not in {"native", "argusai-native"}

        used = 0
        nbytes = 0
        if is_acp:
            acp_used = 0
            acp_window = 0
            if session is not None:
                acp_used = max(0, int(getattr(session, "acp_context_used", 0) or 0))
                acp_window = max(0, int(getattr(session, "acp_context_window", 0) or 0))
            elif isinstance(stored, dict):
                acp_used = max(0, int(stored.get("acp_context_used") or 0))
                acp_window = max(0, int(stored.get("acp_context_window") or 0))
            if acp_used > 0:
                used = acp_used
                nbytes = acp_used * 4
            elif session is not None:
                estimator = getattr(session, "estimate_current_context_size", None)
                if callable(estimator):
                    used, nbytes = estimator()
            elif isinstance(stored, dict):
                from argusai.core.assistant.session_budget import estimate_context_size_from_mapping

                used, nbytes = estimate_context_size_from_mapping(stored)
            # Do not fabricate a native endpoint's context window for an ACP
            # runtime that never reported its own window size.
            return {
                "prompt_tokens": max(0, used),
                "prompt_bytes": max(0, nbytes),
                "context_window": max(0, acp_window),
            }

        if session is not None:
            estimator = getattr(session, "estimate_current_context_size", None)
            if callable(estimator):
                used, nbytes = estimator()
            else:
                used = int(getattr(session, "last_prompt_tokens_est", 0) or 0)
                nbytes = int(getattr(session, "last_prompt_bytes", 0) or 0)
        elif isinstance(stored, dict):
            from argusai.core.assistant.session_budget import estimate_context_size_from_mapping

            used, nbytes = estimate_context_size_from_mapping(stored)
        window = 0
        try:
            resolver = getattr(session, "_context_window_tokens", None)
            if callable(resolver):
                window = int(resolver() or 0)
        except Exception:
            window = 0
        if window <= 0:
            try:
                from argusai.core.assistant.session import AssistantSession

                settings = self.settings_mgr.get()
                selection = getattr(session, "native_model_selection", None)
                if session is None and isinstance(stored, dict):
                    selection = stored.get("native_model_selection")
                window = AssistantSession._native_context_window(
                    getattr(settings, "ai_endpoints", None) or [], selection,
                )
            except Exception:
                window = 0
        return {
            "prompt_tokens": max(0, used),
            "prompt_bytes": max(0, nbytes),
            "context_window": max(0, window),
        }

    def get_assistant_token_usage(self, session_id: str) -> dict[str, Any]:
        """Return live cache/token counters without loading history.

        Used by the Agent panel to refresh the context ring / cache popover
        every few seconds while a turn is still running — ``get_assistant_session``
        would re-serialize the full transcript each poll.
        """
        try:
            session_id = self._validate_session_id(session_id)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        session = self._assistant_sessions.get(session_id)
        if session is not None:
            return {
                "ok": True,
                "session_id": session_id,
                "token_usage": dict(session.token_usage_total),
                "last_token_usage": (
                    dict(session.last_token_usage) if session.last_token_usage else None
                ),
                "cache_hit_rate": session.cache_hit_rate(),
                **self._session_prompt_context(session),
            }
        path = self._session_path(session_id)
        if not path.exists():
            return {"ok": False, "error": "session not found"}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        raw = data.get("token_usage_total") if isinstance(data, dict) else None
        token_usage = {
            str(k): int(v or 0)
            for k, v in (raw.items() if isinstance(raw, dict) else [])
        }
        hit = int(token_usage.get("cache_hit_tokens") or 0)
        miss = int(token_usage.get("cache_miss_tokens") or 0)
        denom = hit + miss
        return {
            "ok": True,
            "session_id": session_id,
            "token_usage": token_usage,
            "last_token_usage": None,
            "cache_hit_rate": round(100.0 * hit / denom, 1) if denom > 0 else None,
            **self._session_prompt_context(stored=data if isinstance(data, dict) else None),
        }

    def get_assistant_session(self, session_id: str) -> dict[str, Any]:
        hist = self.get_assistant_history(session_id)
        if not hist.get("ok"):
            return hist
        try:
            session_id = self._validate_session_id(session_id)
            session = self._assistant_sessions.get(session_id)
            if not session and self._session_path(session_id).exists():
                session = self._ensure_session(session_id)
            summary = session.memory_summary if session else ""
            memory_count = len(session.memory_index) if session else 0
            todos = session.todos if session else []
            events = list(session.events[-2000:]) if session else []
            pending_projection = (
                session.pending_confirmation_projection()
                if session else
                {"pending_tool": None, "pending_tools": [], "pending_blocks": []}
            )
            auto_allow_tools = session.auto_approve_tools() if session else []
            auto_approve_mode = (bool(session.user_auto_approve_mode) if session else
                                 bool(getattr(self.settings_mgr.get(), "assistant_auto_approve", False)))
            allow_web_search = bool(session.allow_web_search) if session else self._default_assistant_web_search()
            thinking_enabled = bool(getattr(session, "thinking_enabled", False)) if session else False
            thinking_effort = str(getattr(session, "thinking_effort", "high") or "high") if session else "high"
            channel_live = bool(session.channel_live) if session else True
            engagement_declaration = session.engagement_declaration if session else None
            token_usage_total = dict(session.token_usage_total) if session else {}
            last_token_usage = dict(session.last_token_usage) if session and session.last_token_usage else None
            cache_hit_rate = session.cache_hit_rate() if session else None
            runtime_binding = (
                session.runtime_binding.to_dict()
                if session is not None
                else self._assistant_runtime_binding(session_id).to_dict()
            )
            active_stream = None
            for run_id, stream in reversed(
                list(getattr(self, "_assistant_streams", {}).items())
            ):
                if (
                    stream.get("session_id") != session_id
                    or bool(stream.get("done"))
                ):
                    continue
                lock = stream.get("lock")
                if lock is not None:
                    with lock:
                        event_count = len(stream.get("events") or [])
                else:
                    event_count = len(stream.get("events") or [])
                job = stream.get("job")
                active_stream = {
                    "run_id": str(run_id),
                    "event_count": event_count,
                    "cron_job_id": str(stream.get("cron_job_id") or ""),
                    "job": job.to_dict() if job is not None else None,
                }
                break
        except Exception:
            session = None
            summary = ""
            memory_count = 0
            todos = []
            events = []
            pending_projection = {
                "pending_tool": None,
                "pending_tools": [],
                "pending_blocks": [],
            }
            auto_allow_tools = []
            auto_approve_mode = False
            allow_web_search = self._default_assistant_web_search()
            thinking_enabled = False
            thinking_effort = "high"
            channel_live = False
            engagement_declaration = None
            token_usage_total = {}
            last_token_usage = None
            cache_hit_rate = None
            from argusai.core.agent_runtimes import normalize_session_runtime_binding

            runtime_binding = normalize_session_runtime_binding(None).to_dict()
            active_stream = None
        return {
            "ok": True,
            "session_id": hist.get("session_id"),
            "name": hist.get("name"),
            "note": hist.get("note") or "",
            "message_count": len(hist.get("history") or []),
            "memory_summary": summary,
            "memory_count": memory_count,
            "todos": todos,
            "events": events,
            "auto_allow_tools": auto_allow_tools,
            "auto_approve_mode": auto_approve_mode,
            "allow_web_search": allow_web_search,
            "thinking_enabled": thinking_enabled,
            "thinking_effort": thinking_effort,
            "channel_live": channel_live,
            "engagement_declaration": engagement_declaration,
            "runtime": runtime_binding,
            "active_stream": active_stream,
            "history": hist.get("history") or [],
            "token_usage": token_usage_total,
            "last_token_usage": last_token_usage,
            "cache_hit_rate": cache_hit_rate,
            "current_case_id": str(
                getattr(session, "current_case_id", "")
                if session is not None
                else (hist.get("current_case_id") or "")
            ),
            **self._session_prompt_context(session),
            **pending_projection,
        }

    def get_target_map(self, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Resolve the target asset & relation map for a conversation, scan task, or Case."""
        p = params if isinstance(params, dict) else {}
        session_id = str(p.get("session_id") or "").strip()
        task_id = str(p.get("task_id") or "").strip()
        case_id = str(p.get("case_id") or "").strip()
        target = str(p.get("target") or "").strip()
        status_filter = str(p.get("status_filter") or "").strip()
        kind_filter = str(p.get("kind_filter") or "").strip()
        try:
            from argusai.core.tools.case_mcp import _resolve_case_store, target_map_get

            result = target_map_get(
                self,
                case_id=case_id,
                target=target,
                task_id=task_id,
                status_filter=status_filter,
                kind_filter=kind_filter,
                include_mindmap=True,
                _session_id=session_id,
            )
            cases = _resolve_case_store(self).list_cases(limit=30)
            return {**result, "cases": cases}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "has_map": False, "nodes": [], "edges": [], "cases": []}



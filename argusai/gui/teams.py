"""Global standing Agent Teams.

A *team* is a first-class, cross-session entity (unlike the per-chat
``spawn_team`` roster). Each team is backed by one reserved lead session
(``team-<id>``); the team's members are that lead's depth-1 child Agents, so
the whole existing child-Agent lifecycle (spawn / run / wait / confirm /
persist / crash-recovery) is reused unchanged. Team metadata (name, objective)
lives in ``<sessions_dir>/_teams/<id>.json``; members persist in the normal
``<sessions_dir>/_agents/team-<id>/`` directory.

The depth-1 boundary is deliberately kept: members are leaves (they cannot
recruit further Agents — ``_AGENT_CONTROL_TOOLS`` stay stripped from children),
so only the user or the team lead adds members.
"""

from __future__ import annotations

import importlib
import inspect
import logging
import shutil
import threading
import time

from argusai.core.assistant.team_room import (
    LEAD_SESSION_PREFIX,
    TEAM_ID_RE,
    TEAM_MSG_CONTENT_LIMIT,
    TEAM_ROOM_MAX_HOPS,
    TeamRoomStore,
    _GROUP_MSG_MARKERS,
    _PRIVATE_MSG_MARKER,
    is_bare_cancel_notice,
    lead_session_id,
    parse_team_mentions,
    validate_team_id,
)

from .assistant_common import *  # noqa: F401,F403 — Path/json/time/AssistantSession/debug_log

log = logging.getLogger("argusai.gui.teams")

_TEAM_ID_RE = TEAM_ID_RE
_TEAM_ACTIVE_STATES = {"queued", "running", "closing"}
_TEAM_ROOM_LOCK_INIT = threading.Lock()
_TEAM_MSG_CONTENT_LIMIT = TEAM_MSG_CONTENT_LIMIT
_TEAM_ROOM_MAX_HOPS = TEAM_ROOM_MAX_HOPS
_is_bare_cancel_notice = is_bare_cancel_notice


def _filter_kwargs_for_callable(fn: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """Pass only keyword arguments accepted by ``fn`` unless it takes ``**kwargs``."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return kwargs
    params = sig.parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kwargs
    return {
        k: v
        for k, v in kwargs.items()
        if k in params
        and params[k].kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    }


def _import_worktree_pool() -> Any | None:
    for module_name in (
        "argusai.core.workspace.worktree_pool",
        "argusai.core.assistant.worktree_pool",
        "argusai.core.agent_runtimes.worktree_pool",
    ):
        try:
            return importlib.import_module(module_name)
        except ImportError:
            continue
    return None


def _push_teams(payload: dict[str, Any]) -> None:
    """Best-effort live-push on the ``teams`` channel (no-op without a window)."""
    try:
        from .live_push import push_ui

        push_ui("teams", payload or {})
    except Exception:
        pass


class TeamsMixin:
    # ------------------------------------------------------------------ paths
    @property
    def _teams_dir(self) -> Path:
        p = self._sessions_dir / "_teams"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def _team_room_lock(self) -> threading.RLock:
        lock = getattr(self, "_team_room_mutex", None)
        if lock is None:
            # Member completions run on different threads. Publish one lock
            # per API instance before any room read/modify/write transaction.
            with _TEAM_ROOM_LOCK_INIT:
                lock = getattr(self, "_team_room_mutex", None)
                if lock is None:
                    lock = threading.RLock()
                    self._team_room_mutex = lock
        return lock

    @property
    def _team_room_store(self) -> TeamRoomStore:
        return TeamRoomStore(self._teams_dir, lock=self._team_room_lock)

    def _validate_team_id(self, team_id: str) -> str:
        return validate_team_id(team_id)

    def _team_path(self, team_id: str) -> Path:
        return self._team_room_store.team_path(team_id)

    def _team_lead_session_id(self, team_id: str) -> str:
        return lead_session_id(team_id)

    def _team_manager(self, team_id: str):
        from argusai.core.assistant.agent_threads import get_agent_thread_manager

        lead = self._ensure_session(self._team_lead_session_id(team_id))
        return get_agent_thread_manager(lead)

    # ------------------------------------------------------------- projection
    @staticmethod
    def _team_status_summary(members: list[dict[str, Any]]) -> dict[str, Any]:
        counts: dict[str, int] = {}
        attention = 0
        for m in members:
            status = str(m.get("status") or "")
            counts[status] = counts.get(status, 0) + 1
            pending = m.get("pending_confirmation")
            if isinstance(pending, dict) and (pending.get("pending_tools") or pending.get("pending_tool")):
                attention += 1
        active = sum(counts.get(s, 0) for s in _TEAM_ACTIVE_STATES)
        if attention:
            overall = "attention"
        elif active:
            overall = "running"
        elif counts.get("failed"):
            overall = "failed"
        elif members:
            overall = "idle"
        else:
            overall = "empty"
        return {
            "overall": overall,
            "member_count": len(members),
            "active": active,
            "attention": attention,
            "counts": counts,
        }

    def _team_meta(self, team_id: str) -> dict[str, Any]:
        return self._team_room_store.load_meta(team_id)

    def _save_team_meta(self, team_id: str, data: dict[str, Any]) -> None:
        self._team_room_store.save_meta(team_id, data)

    def _append_team_message(
        self,
        team_id: str,
        *,
        content: str,
        target_agent_ids: list[str],
        target_roles: list[str],
        role: str = "user",
        sender: str = "leader",
        sender_agent_id: str = "",
        sender_role: str = "",
        visibility: str = "group",
        participant_agent_ids: list[str] | None = None,
        attachments: list[dict[str, Any]] | None = None,
        room_hop_count: int = 0,
        turn_id: str = "",
        message_id: str = "",
    ) -> dict[str, Any]:
        return self._team_room_store.append_message(
            team_id,
            content=content,
            target_agent_ids=target_agent_ids,
            target_roles=target_roles,
            role=role,
            sender=sender,
            sender_agent_id=sender_agent_id,
            sender_role=sender_role,
            visibility=visibility,
            participant_agent_ids=participant_agent_ids,
            attachments=attachments,
            room_hop_count=room_hop_count,
            turn_id=turn_id,
            message_id=message_id,
        )

    def _team_room_context(
        self,
        team_id: str,
        agent_id: str,
        *,
        through_sequence: int | None = None,
        consume: bool = True,
        exclude_message_ids: set[str] | None = None,
    ) -> tuple[str, int]:
        """Format unread room messages for one member and optionally advance its cursor."""
        return self._team_room_store.build_room_context(
            team_id,
            agent_id,
            through_sequence=through_sequence,
            consume=consume,
            exclude_message_ids=exclude_message_ids,
        )

    def _set_team_room_cursor(
        self,
        team_id: str,
        agent_id: str,
        sequence: int,
        *,
        expected_sequence: int | None = None,
    ) -> None:
        self._team_room_store.set_cursor(
            team_id,
            agent_id,
            sequence,
            expected_sequence=expected_sequence,
        )

    def _push_member_reply_scope(self, team_id: str, agent_id: str, visibility: str) -> None:
        """Remember visibility for one queued member turn, without replacing earlier ones."""
        self._team_room_store.push_reply_scope(team_id, agent_id, visibility)

    def _pop_member_reply_scope(self, team_id: str, agent_id: str) -> str | None:
        """Pop the oldest queued visibility scope for an untagged member reply."""
        return self._team_room_store.pop_reply_scope(team_id, agent_id)

    def _set_member_hop_count(self, team_id: str, agent_ids: list[str], hop_count: int) -> None:
        """Persist the latest Team Room hop count for one or more members."""
        self._team_room_store.set_member_hop_count(team_id, agent_ids, hop_count)

    def _member_hop_count(self, team_id: str, agent_id: str) -> int:
        return self._team_room_store.get_member_hop_count(team_id, agent_id)

    def _record_team_loop_capped(
        self,
        team_id: str,
        *,
        message_id: str,
        sender_id: str,
        sender_role: str,
        hop_count: int,
        max_hops: int,
    ) -> dict[str, Any]:
        """Record a concise circuit-breaker event when peer routing reaches ``max_hops``."""
        return self._team_room_store.record_loop_capped(
            team_id,
            message_id=message_id,
            sender_id=sender_id,
            sender_role=sender_role,
            hop_count=hop_count,
            max_hops=max_hops,
        )

    def _discard_one_reply_scope(self, team_id: str, agent_id: str, visibility: str) -> None:
        """Drop the token for a turn that already carried its own visibility."""
        self._team_room_store.discard_reply_scope(team_id, agent_id, visibility)

    def team_member_room_context(
        self,
        parent_session_id: str,
        agent_id: str,
        *,
        input_refs: list[str] | None = None,
    ) -> str:
        """Core hook: provide and consume unread room messages before a member turn."""
        sid = str(parent_session_id or "")
        if not sid.startswith(LEAD_SESSION_PREFIX):
            return ""
        team_id = sid[len(LEAD_SESSION_PREFIX):]
        try:
            return self._team_room_store.build_member_turn_context(
                team_id,
                str(agent_id or ""),
                input_refs=input_refs,
            )
        except Exception:
            log.debug("cannot provide Team Room context", exc_info=True)
            return ""

    @staticmethod
    def _mentioned_member_ids(content: str, roster: list[dict[str, Any]], sender_id: str) -> list[str]:
        return parse_team_mentions(content, roster, sender_id)

    def publish_team_member_output(
        self,
        parent_session_id: str,
        agent_id: str,
        role_name: str,
        content: str,
        visibility: str | None = None,
        *,
        turn_id: str = "",
        message_id: str = "",
        room_hop_count: int | None = None,
    ) -> None:
        """Persist a member reply and queue public messages for its teammates."""
        sid = str(parent_session_id or "")
        text = str(content or "").strip()
        if not sid.startswith(LEAD_SESSION_PREFIX) or not text:
            return
        team_id = sid[len(LEAD_SESSION_PREFIX):]
        sender_id = str(agent_id or "")
        try:
            manager = self._team_manager(team_id)
            roster = manager.list().get("agents", [])
            sender_entry = next(
                (item for item in roster if str(item.get("agent_id") or "") == sender_id),
                None,
            )
            if sender_entry is None or str(sender_entry.get("status") or "") == "closed":
                return
            # A tagged turn uses its own visibility, even if a private send was
            # queued behind it. Untagged completions honor the oldest queued
            # scope in ``member_reply_scopes`` before defaulting to group.
            if visibility in {"private", "group"}:
                self._discard_one_reply_scope(team_id, sender_id, visibility)
            else:
                visibility = self._pop_member_reply_scope(team_id, sender_id) or "group"
            # Closing the app cancels in-flight members. That marker is not a
            # reply and should not sit in the room after the next launch.
            if _is_bare_cancel_notice(text):
                return
            hop_count = (
                max(0, int(room_hop_count))
                if room_hop_count is not None
                else (
                    self._member_hop_count(team_id, sender_id)
                    if visibility == "group"
                    else 0
                )
            )
            mentioned = (
                self._mentioned_member_ids(text, roster, sender_id)
                if visibility == "group"
                else []
            )
            target_roles = [
                str(item.get("role") or "member")
                for item in roster
                if str(item.get("agent_id") or "") in set(mentioned)
            ]
            entry = self._append_team_message(
                team_id,
                content=text,
                target_agent_ids=mentioned,
                target_roles=target_roles,
                role="assistant",
                sender="member",
                sender_agent_id=sender_id,
                sender_role=str(role_name or "member"),
                visibility=visibility,
                participant_agent_ids=(
                    [sender_id]
                    if visibility == "private"
                    else []
                ),
                room_hop_count=hop_count,
                turn_id=turn_id,
                message_id=message_id,
            )
            recipients = [
                str(item.get("agent_id") or "") for item in roster
                if str(item.get("agent_id") or "") != sender_id
                and str(item.get("status") or "") != "closed"
            ] if visibility == "group" else []
            self._route_team_room_message(team_id, entry, manager, recipients, original_content=text)
            _push_teams({"team_id": team_id, "reason": "member_message"})
        except Exception:
            log.debug("cannot publish Team Room member output", exc_info=True)

    def _route_team_room_message(
        self,
        team_id: str,
        entry: dict[str, Any],
        manager: Any,
        recipients: list[str],
        *,
        original_content: str | None = None,
        max_hops: int = _TEAM_ROOM_MAX_HOPS,
    ) -> None:
        """Deliver public peer traffic independently of its background read cursor."""
        if entry.get("visibility") == "private":
            return
        message_id = str(entry.get("id") or "")
        if not message_id:
            return
        sender_id = str(entry.get("sender_agent_id") or "")
        sender_role = str(entry.get("sender_role") or "member")
        content = str(entry.get("content") or "").strip()
        if not content:
            return
        candidates = [
            target_id
            for target_id in dict.fromkeys(recipients)
            if target_id and target_id != sender_id
        ]
        if not candidates:
            return
        live_statuses: dict[str, str] | None = None
        try:
            listed = manager.list()
            if isinstance(listed, dict) and isinstance(listed.get("agents"), list):
                live_statuses = {
                    str(item.get("agent_id") or ""): str(item.get("status") or "")
                    for item in listed["agents"]
                    if isinstance(item, dict)
                }
        except Exception:
            live_statuses = None
        if live_statuses is not None:
            candidates = [
                target_id
                for target_id in candidates
                if target_id in live_statuses and live_statuses[target_id] != "closed"
            ]
        if not candidates:
            return
        hop_count = max(0, int(entry.get("room_hop_count") or 0))
        hop_limit = max(0, int(max_hops))
        if hop_count >= hop_limit:
            self._record_team_loop_capped(
                team_id,
                message_id=message_id,
                sender_id=sender_id,
                sender_role=sender_role,
                hop_count=hop_count,
                max_hops=hop_limit,
            )
            _push_teams({"team_id": team_id, "reason": "team_loop_capped"})
            return
        original = str(original_content or content).strip()
        roles_by_id = dict(zip(entry.get("target_agent_ids") or [], entry.get("target_roles") or []))
        explicit_targets = set(entry.get("target_agent_ids") or [])
        routed_targets: list[str] = []
        for target_id in candidates:
            try:
                explicit = target_id in explicit_targets
                envelope = (
                    ("[Team Room · explicit peer @mention]\n" if explicit else "[Team Room · group message]\n")
                    + f"Message: {message_id}\nFrom: @{sender_role}\n"
                    + ("You were explicitly mentioned.\n\n" if explicit else "Shared group context; you were not explicitly mentioned.\n\n")
                )
                request = content
                if len(original) > len(content):
                    # The room preview is bounded, but an @request after that
                    # preview must still reach its recipient. Keep the actual
                    # request's surrounding context and make the omission clear.
                    role = str(roles_by_id.get(target_id) or "").lower() if explicit else ""
                    lowered = original.lower()
                    position = lowered.rfind(f"@{role}") if role else -1
                    if position < 0 and explicit:
                        position = max(lowered.rfind(token) for token in ("@all", "@everyone", "@全体", "@全员"))
                    if explicit:
                        if position < 0:
                            position = len(original) - 1
                        start = max(0, position - 10000)
                        request = (
                            "[Long message truncated: excerpt around your @mention; "
                            "request missing details from the sender if needed.]\n"
                            + original[start:start + 23000]
                        )
                    else:
                        request = original[:11000] + "\n[Long group message truncated; middle omitted.]\n" + original[-11000:]
                result = manager.send_input(
                    target_id,
                    envelope + request,
                    resume=True,
                    room_visibility="group",
                    interrupt=False,
                    input_ref=message_id,
                    coalesce_key="" if explicit else "team-room",
                )
                if not result.get("ok"):
                    log.debug("Team Room mention %s was not accepted for %s: %s", message_id, target_id, result.get("error"))
                    continue
                routed_targets.append(target_id)
                # Reading and delivery have different acknowledgements. Only
                # the context provider advances the read cursor; accepting this
                # message must not skip older, still-unread shared room context.
            except Exception:
                log.debug("cannot queue Team Room mention %s for %s", message_id, target_id, exc_info=True)
        if routed_targets:
            self._set_member_hop_count(team_id, routed_targets, hop_count + 1)

    def _team_projection(
        self,
        team_id: str,
        *,
        include_members: bool = False,
    ) -> dict[str, Any]:
        data = self._team_meta(team_id)
        try:
            members = self._team_manager(team_id).list().get("agents", [])
        except Exception:
            members = []
        summary = self._team_status_summary(members)
        out: dict[str, Any] = {
            "team_id": data["team_id"],
            "name": str(data.get("name") or "")[:120],
            "objective": str(data.get("objective") or "")[:4000],
            "greenlight": bool(data.get("greenlight")),
            "created_at": data.get("created_at", 0),
            "updated_at": data.get("updated_at", 0),
            "status": summary,
        }
        if include_members:
            out["members"] = members
        else:
            out["members_preview"] = [
                {
                    "agent_id": m.get("agent_id"),
                    "role": m.get("role"),
                    "status": m.get("status"),
                    "status_message": m.get("status_message") or "",
                    "objective": str(m.get("objective") or "")[:160],
                    "summary": str(m.get("summary") or "")[:160],
                    "tool_calls": int(m.get("tool_calls") or 0),
                    "updated_at": m.get("updated_at") or 0,
                    "pending_confirmation": m.get("pending_confirmation"),
                    "deferred_start": bool(m.get("deferred_start")),
                }
                for m in members[:6]
            ]
        return out

    # ------------------------------------------------------------------ CRUD
    def list_teams(self) -> dict[str, Any]:
        """List every standing team with its live aggregated status."""
        teams: list[dict[str, Any]] = []
        try:
            for tid in self._team_room_store.list_team_ids():
                try:
                    teams.append(self._team_projection(tid))
                except Exception:
                    continue
        except OSError as exc:
            return {"ok": False, "error": str(exc), "teams": []}
        teams.sort(key=lambda t: float(t.get("updated_at") or 0), reverse=True)
        return {"ok": True, "teams": teams}

    def create_team(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Create a standing team. ``payload`` = {name, objective, preset?}."""
        payload = payload if isinstance(payload, dict) else {}
        name = str(payload.get("name") or "").strip()[:120]
        objective = str(payload.get("objective") or "").strip()[:4000]
        preset = str(payload.get("preset") or "").strip().lower()
        try:
            record = self._team_room_store.create_team(name, objective)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        team_id = record["team_id"]
        name = record["name"]
        objective = record["objective"]
        # Materialize the lead session so the members directory exists, then
        # spawn the preset squad. ``spawn_team`` needs a mission — fall back to
        # the team name when the user left the objective blank so the preset
        # still produces members instead of silently doing nothing.
        preset_result: dict[str, Any] | None = None
        try:
            mgr = self._team_manager(team_id)
            if preset:
                mission = objective or name or "按预设阵容开展安全工作"
                preset_result = mgr.spawn_team(
                    team=name,
                    preset=preset,
                    objective=mission,
                    start_immediately=False,
                )
        except Exception:
            log.debug("team preset spawn failed for %s", team_id, exc_info=True)
        projection = self._team_projection(team_id, include_members=True)
        _push_teams({"team_id": team_id, "reason": "created"})
        out: dict[str, Any] = {"ok": True, "team": projection}
        if isinstance(preset_result, dict):
            out["preset_spawned"] = int(preset_result.get("spawned") or 0)
            if preset_result.get("errors"):
                out["preset_errors"] = preset_result.get("errors")
        return out

    def get_team(self, team_id: str) -> dict[str, Any]:
        """Read one team with its full member roster."""
        try:
            return {"ok": True, "team": self._team_projection(team_id, include_members=True)}
        except FileNotFoundError:
            return {"ok": False, "error": "team not found"}
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def get_team_chat(
        self,
        team_id: str,
        since_ts: float = 0,
        limit: int = 0,
    ) -> dict[str, Any]:
        """Merge every member transcript into one chronological group chat."""
        try:
            tid = self._validate_team_id(team_id)
            self._team_meta(tid)
            manager = self._team_manager(tid)
            roster = manager.list().get("agents", [])
            member_details: dict[str, dict[str, Any]] = {}
            for member in roster:
                agent_id = str(member.get("agent_id") or "")
                detail_result = manager.get(agent_id, include_detail=True)
                detail = detail_result.get("agent") if isinstance(detail_result, dict) else None
                if isinstance(detail, dict):
                    member_details[agent_id] = detail
            return self._team_room_store.get_chat_merged(
                tid,
                roster,
                member_details,
                since_ts=since_ts,
                limit=limit,
            )
        except FileNotFoundError:
            return {"ok": False, "error": "team not found", "messages": []}
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc), "messages": []}

    def send_team_message(
        self,
        team_id: str,
        message: str = "",
        agent_ids: list[str] | None = None,
        visibility: str = "group",
        attachments: list[dict[str, Any]] | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send one group-chat command to all members or selected recipients."""
        text = str(message or "").strip()
        attachment_rows = [
            dict(item)
            for item in (attachments or [])
            if isinstance(item, dict)
        ][:8]
        if not text and not attachment_rows:
            return {"ok": False, "error": "message or attachments are required"}
        if not text:
            text = "请处理本条消息附带的文件。"
        try:
            tid = self._validate_team_id(team_id)
            manager = self._team_manager(tid)
            roster = manager.list().get("agents", [])
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

        requested = {
            str(item or "").strip()
            for item in (agent_ids or [])
            if str(item or "").strip()
        }
        targets = [
            item
            for item in roster
            if not requested or str(item.get("agent_id") or "") in requested
        ]
        if not targets:
            return {"ok": False, "error": "no matching team members"}
        visibility_s = "private" if str(visibility or "").lower() == "private" else "group"
        if visibility_s == "private" and len(targets) != 1:
            return {"ok": False, "error": "private team messages require exactly one member"}

        intended_ids = [str(item.get("agent_id") or "") for item in targets]
        intended_roles = [str(item.get("role") or "member") for item in targets]
        entry = self._append_team_message(
            tid,
            content=text,
            target_agent_ids=intended_ids,
            target_roles=intended_roles,
            visibility=visibility_s,
            participant_agent_ids=intended_ids if visibility_s == "private" else [],
            attachments=attachment_rows,
        )
        sequence = int(entry.get("sequence") or 0)
        delivered: list[str] = []
        errors: list[dict[str, str]] = []
        roles: list[str] = []
        for target in targets:
            agent_id = str(target.get("agent_id") or "")
            role_name = str(target.get("role") or "member")
            option_patch: dict[str, Any] = {}
            if isinstance(options, dict):
                if (
                    "allow_web_search" in options
                    and bool(options.get("allow_web_search"))
                    != bool(target.get("allow_web_search", True))
                ):
                    option_patch["allow_web_search"] = bool(options.get("allow_web_search"))
                requested_mode = str(options.get("approval_mode") or "").strip()
                if (
                    requested_mode in {"manual", "leader_auto"}
                    and requested_mode != str(target.get("approval_mode") or "leader_auto")
                ):
                    option_patch["approval_mode"] = requested_mode
            if option_patch:
                manager.update(agent_id, option_patch)
            prior_context, previous_cursor = self._team_room_context(
                tid,
                agent_id,
                through_sequence=max(0, sequence - 1),
                consume=True,
            )
            self._set_team_room_cursor(tid, agent_id, sequence)
            self._set_member_hop_count(tid, [agent_id], 0)
            self._push_member_reply_scope(tid, agent_id, visibility_s)
            if visibility_s == "private":
                address = f"{_PRIVATE_MSG_MARKER}\n"
            else:
                address = (
                    f"{_GROUP_MSG_MARKERS[0]} Reply only if it @mentions your exact role, "
                    "assigns your objective, or you have new evidence, a correction, "
                    "or a concrete handoff. Do not reply just to agree or restate. "
                    "Otherwise call team_room_pass as your only action and write nothing.]\n"
                )
            turn_text = address + text
            if prior_context:
                turn_text = prior_context + "\n\n" + turn_text
            result = manager.send_input(
                agent_id,
                turn_text,
                resume=True,
                attachments=attachment_rows,
                room_visibility=visibility_s,
            )
            if result.get("ok"):
                delivered.append(agent_id)
                roles.append(role_name)
            else:
                self._set_team_room_cursor(tid, agent_id, previous_cursor, expected_sequence=sequence)
                self._discard_one_reply_scope(tid, agent_id, visibility_s)
                errors.append({
                    "agent_id": agent_id,
                    "role": role_name,
                    "error": str(result.get("error") or "send failed"),
                })
        if delivered:
            _push_teams({"team_id": tid, "reason": "message_sent"})
        return {
            "ok": bool(delivered),
            "delivered": delivered,
            "delivered_count": len(delivered),
            "errors": errors,
            "message": entry,
        }

    def update_team(self, team_id: str, patch: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            raw_patch = patch if isinstance(patch, dict) else {}
            allowed = {k: raw_patch[k] for k in ("name", "objective") if k in raw_patch}
            self._team_room_store.update_meta(team_id, allowed)
        except FileNotFoundError:
            return {"ok": False, "error": "team not found"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        _push_teams({"team_id": self._validate_team_id(team_id), "reason": "updated"})
        return {"ok": True, "team": self._team_projection(team_id, include_members=True)}

    def rename_team(self, team_id: str, name: str) -> dict[str, Any]:
        return self.update_team(team_id, {"name": name})

    def delete_team(self, team_id: str) -> dict[str, Any]:
        """Delete a team: cancel members, drop the lead session, remove storage."""
        try:
            tid = self._validate_team_id(team_id)
            self._team_path(tid)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        lead_id = self._team_lead_session_id(tid)
        try:
            self._drop_session_runtime(lead_id)
        except Exception:
            pass
        # Remove the members directory (``_agents/team-<id>/``).
        try:
            agents_dir = self._sessions_dir / "_agents" / lead_id
            if agents_dir.is_dir():
                shutil.rmtree(agents_dir, ignore_errors=True)
        except Exception:
            pass
        # Remove the dangling lead session JSON / sandbox if any.
        try:
            self._remove_session_storage(lead_id)
        except Exception:
            pass
        try:
            removed = self._team_room_store.delete_team_file(tid)
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        _push_teams({"team_id": tid, "reason": "deleted"})
        return {"ok": True, "team_id": tid, "removed": removed}

    # --------------------------------------------------------------- members
    def add_team_member(self, team_id: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Recruit one member into a team and leave them waiting.

        The objective is the assignment, not a command to start. The member
        runs on the first team-room message, same as a preset squad.

        ``payload`` = {role, objective, context, expected_output, permission,
        requested_tools, model, backend?, runtime_id?, use_worktree?}.
        ``permission`` defaults to ``readonly`` and ``backend`` to ``native``.
        """
        payload = payload if isinstance(payload, dict) else {}
        try:
            meta = self._team_meta(team_id)
        except FileNotFoundError:
            return {"ok": False, "error": "team not found"}
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        role = str(payload.get("role") or "").strip()
        objective = str(payload.get("objective") or "").strip()
        if not role or not objective:
            return {"ok": False, "error": "member role and objective are required"}
        backend = str(payload.get("backend") or "native").strip().lower()
        if backend not in {"native", "acp"}:
            return {"ok": False, "error": "backend must be native or acp"}
        runtime_id = str(payload.get("runtime_id") or "").strip()
        use_worktree = bool(payload.get("use_worktree", False))
        requested = payload.get("requested_tools")
        requested = requested if isinstance(requested, (list, tuple)) else ()
        manager = self._team_manager(team_id)
        base_kwargs: dict[str, Any] = {
            "role": role,
            "objective": objective,
            "context": str(payload.get("context") or meta.get("objective") or ""),
            "expected_output": str(payload.get("expected_output") or ""),
            "permission": str(payload.get("permission") or "readonly"),
            "scope_ref": str(payload.get("scope_ref") or ""),
            "requested_tools": requested,
            "team": str(meta.get("name") or team_id)[:80],
            "approval_mode": str(payload.get("approval_mode") or "leader_auto"),
            "allow_web_search": bool(payload.get("allow_web_search", True)),
            "start_immediately": False,
            "use_worktree": use_worktree,
        }
        if backend == "acp":
            if not runtime_id:
                return {"ok": False, "error": "runtime_id is required for acp team members"}
            spawn_ext = getattr(manager, "spawn_external", None)
            if not callable(spawn_ext):
                return {"ok": False, "error": "manager does not support acp members"}
            ext_kwargs = {"runtime_id": runtime_id, **base_kwargs}
            result = spawn_ext(**_filter_kwargs_for_callable(spawn_ext, ext_kwargs))
        else:
            native_kwargs = {"model": str(payload.get("model") or ""), **base_kwargs}
            spawn_fn = manager.spawn
            result = spawn_fn(**_filter_kwargs_for_callable(spawn_fn, native_kwargs))
        if result.get("ok"):
            if meta.get("greenlight"):
                agent_id = str((result.get("agent") or {}).get("agent_id") or "")
                if agent_id:
                    manager.set_greenlight(agent_id, True)
            try:
                self.update_team(team_id, {})  # bump updated_at + push
            except Exception:
                _push_teams({"team_id": self._validate_team_id(team_id), "reason": "member_added"})
        return result

    def update_team_member(
        self,
        team_id: str,
        agent_id: str,
        patch: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Edit role/objective/capabilities/model for one persistent member."""
        try:
            result = self._team_manager(team_id).update(
                str(agent_id or ""),
                patch if isinstance(patch, dict) else {},
            )
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        if result.get("ok"):
            _push_teams({
                "team_id": self._validate_team_id(team_id),
                "agent_id": str(agent_id or ""),
                "reason": "member_updated",
            })
        return result

    def list_team_member_models(self, refresh: bool = False) -> dict[str, Any]:
        """List every configured model grouped by endpoint for member assignment."""
        list_models = getattr(self, "list_session_models", None)
        if callable(list_models):
            try:
                result = list_models("", bool(refresh), "", {})
                if result.get("ok"):
                    rows: list[dict[str, Any]] = []
                    for item in result.get("models") or []:
                        if not isinstance(item, dict):
                            continue
                        endpoint_name = str(item.get("name") or "").strip()
                        model_name = str(
                            item.get("model")
                            or item.get("value")
                            or ""
                        ).strip()
                        if not endpoint_name or not model_name:
                            continue
                        rows.append({
                            **item,
                            "endpoint": endpoint_name,
                            "model": model_name,
                            "value": f"{endpoint_name}::{model_name}",
                            "label": model_name,
                        })
                    return {
                        "ok": True,
                        "models": rows,
                        "stale": bool(result.get("stale")),
                        "warning": str(result.get("warning") or ""),
                    }
            except Exception:
                log.debug("full Team model inventory failed; using settings fallback", exc_info=True)
        try:
            settings = self.settings_mgr.get()
            endpoints = list(getattr(settings, "ai_endpoints", None) or [])
        except Exception as exc:
            return {"ok": False, "error": str(exc), "models": []}
        models: list[dict[str, Any]] = []
        seen: set[str] = set()
        for endpoint in endpoints:
            if not bool(getattr(endpoint, "enabled", True)):
                continue
            name = str(getattr(endpoint, "name", "") or "").strip()
            configured_models = list(getattr(endpoint, "models", None) or [])
            active_model = str(getattr(endpoint, "model", "") or "").strip()
            for model in dict.fromkeys([active_model, *configured_models]):
                model = str(model or "").strip()
                value = f"{name}::{model}" if name and model else name or model
                if not value or value.lower() in seen:
                    continue
                seen.add(value.lower())
                models.append({
                    "value": value,
                    "name": name or model,
                    "endpoint": name or model,
                    "model": model,
                    "label": model or name,
                    "active": model == active_model,
                })
        return {"ok": True, "models": models}

    def get_team_sandboxes(self, team_id: str) -> dict[str, Any]:
        """List every member sandbox so the Team workspace can open each one."""
        from argusai.core.workspace.session_sandbox import get_session_sandbox_summary

        try:
            tid = self._validate_team_id(team_id)
            members = self._team_manager(tid).list().get("agents", [])
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc), "sandboxes": []}
        rows: list[dict[str, Any]] = []
        lead_id = self._team_lead_session_id(tid)
        try:
            lead_summary = get_session_sandbox_summary(self._sessions_dir, lead_id)
        except Exception as exc:
            lead_summary = {"exists": False, "error": str(exc)}
        rows.append({
            "agent_id": lead_id,
            "role": "",
            "kind": "team",
            "session_id": lead_id,
            **(lead_summary if isinstance(lead_summary, dict) else {}),
        })
        for member in members:
            session_id = str(
                member.get("child_session_id")
                or member.get("agent_id")
                or ""
            )
            if not session_id:
                continue
            try:
                summary = get_session_sandbox_summary(self._sessions_dir, session_id)
            except Exception as exc:
                summary = {"exists": False, "error": str(exc)}
            rows.append({
                "agent_id": str(member.get("agent_id") or ""),
                "role": str(member.get("role") or "member"),
                "session_id": session_id,
                **(summary if isinstance(summary, dict) else {}),
            })
        return {"ok": True, "team_id": tid, "sandboxes": rows}

    def get_team_token_usage(self, team_id: str) -> dict[str, Any]:
        """Aggregate token/cache counters for the team and each member."""
        try:
            tid = self._validate_team_id(team_id)
            manager = self._team_manager(tid)
            members = manager.list().get("agents", [])
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc), "members": [], "total": {}}
        total: dict[str, int] = {}
        rows: list[dict[str, Any]] = []
        for member in members:
            agent_id = str(member.get("agent_id") or "")
            result = manager.get(agent_id, include_detail=True)
            detail = result.get("agent") if isinstance(result, dict) else None
            if not isinstance(detail, dict):
                continue
            usage = detail.get("token_usage")
            usage = usage if isinstance(usage, dict) else {}
            normalized = {str(key): int(value or 0) for key, value in usage.items()}
            for key, value in normalized.items():
                total[key] = total.get(key, 0) + value
            rows.append({
                "agent_id": agent_id,
                "role": str(detail.get("role") or "member"),
                "model": str(detail.get("model") or ""),
                "usage": normalized,
                "cache_hit_rate": detail.get("cache_hit_rate"),
            })
        hit = int(total.get("cache_hit_tokens") or 0)
        miss = int(total.get("cache_miss_tokens") or 0)
        return {
            "ok": True,
            "team_id": tid,
            "members": rows,
            "total": total,
            "cache_hit_rate": round(100.0 * hit / (hit + miss), 1) if hit + miss > 0 else None,
        }

    def get_team_member(self, team_id: str, agent_id: str) -> dict[str, Any]:
        """Read one member's lifecycle and visible conversation transcript."""
        try:
            res = self._team_manager(team_id).get(str(agent_id or ""), include_detail=True)
            if isinstance(res, dict) and res.get("ok") and isinstance(res.get("agent"), dict):
                return {"ok": True, **res["agent"]}
            return res
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def send_team_member_input(self, team_id: str, agent_id: str, message: str = "") -> dict[str, Any]:
        """Interject a steering message to one running member."""
        result = self.send_team_message(
            team_id, message, [str(agent_id or "")], visibility="private"
        )
        if result.get("ok"):
            result["agent_id"] = str(agent_id or "")
        return result

    def confirm_team_member_action(
        self, team_id: str, agent_id: str, confirmation: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Resolve a member's tool-confirmation request."""
        try:
            return self._team_manager(team_id).confirm(
                str(agent_id or ""),
                confirmation if isinstance(confirmation, dict) else {},
            )
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def stop_team_members(self, team_id: str, agent_ids: list[str] | None = None) -> dict[str, Any]:
        """Cancel all (or selected) members' current reply and drop queued turns."""
        try:
            tid = self._validate_team_id(team_id)
            manager = self._team_manager(tid)
            roster = manager.list().get("agents", [])
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc), "stopped": []}
        allowed_ids = (
            {str(item).strip() for item in agent_ids if str(item).strip()}
            if isinstance(agent_ids, (list, tuple, set)) and len(agent_ids) > 0
            else None
        )
        stopped: list[str] = []
        errors: list[dict[str, str]] = []
        for member in roster:
            agent_id = str(member.get("agent_id") or "")
            if not agent_id:
                continue
            if allowed_ids is not None and agent_id not in allowed_ids:
                continue
            result = manager.halt(agent_id)
            if result.get("ok") and result.get("stopped"):
                stopped.append(agent_id)
            elif not result.get("ok"):
                errors.append({
                    "agent_id": agent_id,
                    "error": str(result.get("error") or "stop failed"),
                })
        _push_teams({"team_id": tid, "reason": "members_stopped"})
        return {"ok": True, "stopped": stopped, "stopped_count": len(stopped), "errors": errors}

    def set_team_greenlight(self, team_id: str, enabled: bool = False) -> dict[str, Any]:
        """Turn the main assistant's authorization mode on for every member."""
        try:
            tid = self._validate_team_id(team_id)
            self._team_meta(tid)  # Validate before materializing a lead runtime.
            manager = self._team_manager(tid)
            roster = manager.list().get("agents", [])
            # Roster callbacks may publish while outside the metadata lock.
            # Merge this setting into the latest room snapshot.
            self._team_room_store.update_meta(tid, {"greenlight": bool(enabled)})
        except FileNotFoundError:
            return {"ok": False, "error": "team not found"}
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        applied: list[str] = []
        errors: list[dict[str, str]] = []
        for member in roster:
            agent_id = str(member.get("agent_id") or "")
            if not agent_id:
                continue
            result = manager.set_greenlight(agent_id, bool(enabled))
            if result.get("ok"):
                applied.append(agent_id)
            else:
                errors.append({
                    "agent_id": agent_id,
                    "error": str(result.get("error") or "set_greenlight failed"),
                })
        _push_teams({"team_id": tid, "reason": "greenlight"})
        return {
            "ok": True,
            "greenlight": bool(enabled),
            "applied": applied,
            "errors": errors,
            "team": self._team_projection(tid, include_members=True),
        }

    def pause_team_member(self, team_id: str, agent_id: str) -> dict[str, Any]:
        try:
            return self._team_manager(team_id).pause(str(agent_id or ""))
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    def resume_team_member(self, team_id: str, agent_id: str, message: str = "") -> dict[str, Any]:
        result = self.send_team_message(
            team_id,
            str(message or "继续"),
            [str(agent_id or "")],
            visibility="private",
        )
        if result.get("ok"):
            result["agent_id"] = str(agent_id or "")
        return result

    def close_team_member(self, team_id: str, agent_id: str) -> dict[str, Any]:
        try:
            result = self._team_manager(team_id).close(str(agent_id or ""))
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        _push_teams({"team_id": self._validate_team_id(team_id), "reason": "member_closed"})
        return result

    def delete_team_member(self, team_id: str, agent_id: str) -> dict[str, Any]:
        try:
            result = self._team_manager(team_id).remove(str(agent_id or ""))
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        _push_teams({"team_id": self._validate_team_id(team_id), "reason": "member_removed"})
        return result

    # ------------------------------------------ worktree & warm runtime bridges
    def get_team_member_diff(self, team_id: str, agent_id: str) -> dict[str, Any]:
        """Inspect git diff for a team member's isolated worktree."""
        try:
            tid = self._validate_team_id(team_id)
            res = self._team_manager(tid).get(str(agent_id or ""), include_detail=False)
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        agent = res.get("agent") if isinstance(res, dict) and res.get("ok") else None
        if not isinstance(agent, dict):
            return {"ok": False, "error": str((res or {}).get("error") or "agent not found")}
        worktree_path = str(agent.get("worktree_path") or "").strip()
        if not worktree_path:
            return {"ok": False, "error": "member has no worktree_path"}
        pool = _import_worktree_pool()
        diff_fn = getattr(pool, "worktree_diff", None) if pool is not None else None
        if not callable(diff_fn):
            return {"ok": False, "error": "worktree_pool unavailable"}
        try:
            return diff_fn(worktree_path)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def merge_team_member_worktree(
        self,
        team_id: str,
        agent_id: str,
        strategy: str = "merge",
    ) -> dict[str, Any]:
        """Merge a team member's isolated worktree back into its base branch."""
        try:
            tid = self._validate_team_id(team_id)
            res = self._team_manager(tid).get(str(agent_id or ""), include_detail=False)
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        agent = res.get("agent") if isinstance(res, dict) and res.get("ok") else None
        if not isinstance(agent, dict):
            return {"ok": False, "error": str((res or {}).get("error") or "agent not found")}
        worktree_path = str(agent.get("worktree_path") or "").strip()
        if not worktree_path:
            return {"ok": False, "error": "member has no worktree_path"}
        pool = _import_worktree_pool()
        merge_fn = (
            getattr(pool, "merge_worktree", None) or getattr(pool, "worktree_merge", None)
            if pool is not None
            else None
        )
        if not callable(merge_fn):
            return {"ok": False, "error": "worktree_pool unavailable"}
        strategy_s = str(strategy or "merge").strip().lower() or "merge"
        try:
            out = merge_fn(
                worktree_path,
                **_filter_kwargs_for_callable(merge_fn, {"strategy": strategy_s}),
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if isinstance(out, dict) and out.get("ok"):
            _push_teams({"team_id": tid, "agent_id": str(agent_id or ""), "reason": "worktree_merged"})
        return out

    def cleanup_team_member_worktree(
        self,
        team_id: str,
        agent_id: str,
        delete_branch: bool = False,
    ) -> dict[str, Any]:
        """Remove a team member's isolated worktree and optionally its branch."""
        try:
            tid = self._validate_team_id(team_id)
            res = self._team_manager(tid).get(str(agent_id or ""), include_detail=False)
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        agent = res.get("agent") if isinstance(res, dict) and res.get("ok") else None
        if not isinstance(agent, dict):
            return {"ok": False, "error": str((res or {}).get("error") or "agent not found")}
        worktree_path = str(agent.get("worktree_path") or "").strip()
        if not worktree_path:
            return {"ok": False, "error": "member has no worktree_path"}
        pool = _import_worktree_pool()
        cleanup_fn = (
            getattr(pool, "cleanup_worktree", None)
            or getattr(pool, "worktree_cleanup", None)
            or getattr(pool, "remove_worktree", None)
            if pool is not None
            else None
        )
        if not callable(cleanup_fn):
            return {"ok": False, "error": "worktree_pool unavailable"}
        try:
            out = cleanup_fn(
                worktree_path,
                **_filter_kwargs_for_callable(cleanup_fn, {"delete_branch": bool(delete_branch)}),
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if isinstance(out, dict) and out.get("ok"):
            _push_teams({"team_id": tid, "agent_id": str(agent_id or ""), "reason": "worktree_cleaned"})
        return out

    def list_acp_warm_runtimes(self) -> dict[str, Any]:
        """Return a snapshot of warm ACP runtime pool entries, if available."""
        try:
            from argusai.core.agent_runtimes.acp_pool import get_acp_runtime_pool
        except ImportError:
            return {"ok": True, "available": False, "runtimes": []}
        try:
            snapshot = get_acp_runtime_pool().snapshot()
        except Exception as exc:
            return {"ok": False, "available": True, "error": str(exc), "runtimes": []}
        if isinstance(snapshot, dict):
            return {"ok": True, "available": True, **snapshot}
        if isinstance(snapshot, list):
            return {"ok": True, "available": True, "runtimes": snapshot}
        return {"ok": True, "available": True, "runtimes": []}

    # ------------------------------------------------- live-push integration
    def notify_team_changed_for_session(self, session_id: str) -> None:
        """Hook for the agent-threads live-push wrapper (see ``launch.py``).

        A child-Agent status change on a ``team-<id>`` lead session re-pushes
        the ``teams`` channel so the Team grid / sidebar status animate live.
        """
        sid = str(session_id or "")
        if not sid.startswith(LEAD_SESSION_PREFIX):
            return
        tid = sid[len(LEAD_SESSION_PREFIX):]
        try:
            self._validate_team_id(tid)
        except ValueError:
            return
        _push_teams({"team_id": tid, "reason": "member_status"})

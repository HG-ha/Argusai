"""Assistant tool executors split from the former monolithic module."""

from __future__ import annotations

import inspect
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from .common import *


def channel_turn_session_allowlist(api: Any, kwargs: dict[str, Any]) -> frozenset[str] | None:
    """Sessions a channel-originated turn may search or read.

    Desktop / cron / confirmation turns stay unrestricted (``None``). A channel
    pairing may only see conversations granted to that identity.
    """
    session_id = str(kwargs.get("_session_id") or "").strip()
    session = kwargs.get("_session")
    if session is None and api is not None:
        session = getattr(api, "_assistant_sessions", {}).get(session_id)
    if str(getattr(session, "_current_turn_source", "") or "").lower() != "channel":
        return None
    allowed = {session_id} if session_id else set()
    identity_id = str(getattr(session, "_current_turn_source_ref", "") or "").strip()
    store_fn = getattr(api, "_channels_store", None)
    if callable(store_fn) and identity_id:
        try:
            identity = store_fn().get_identity(identity_id)
        except Exception:
            identity = None
        if identity is not None:
            allowed.update(identity.accessible_session_ids())
    return frozenset(sid for sid in allowed if sid)


def get_app_snapshot(api: Any, **kwargs: Any) -> dict[str, Any]:
    """Return what the user is looking at plus global app state.

    Uses the live UI context pushed from the Vue shell (route, overlays) and
    enriches per-page data (MCP servers, task detail, knowledge, reverse, …).
    """
    from argusai.core.workspace.app_snapshot import build_app_snapshot

    return build_app_snapshot(api)


def search_all_memory(api: Any, query: str = "", limit: int = 10, **kwargs: Any) -> dict[str, Any]:
    """Search assistant sessions' long-term memory/history."""
    allowlist = channel_turn_session_allowlist(api, kwargs)
    return api.search_all_assistant_memory(
        query,
        _safe_int(limit, 10, 1, 50),
        session_ids=list(allowlist) if allowlist is not None else None,
    )


def read_assistant_session(
    api: Any,
    session_id: str,
    role: str = "assistant",
    order: str = "desc",
    offset: int = 0,
    limit: int = 10,
    max_chars: int = 24000,
    **kwargs: Any,
) -> dict[str, Any]:
    """Read visible messages from one assistant session when a summary is insufficient."""
    sid = str(session_id or "").strip()
    if not sid:
        return {"ok": False, "error": "session_id is required", "messages": []}
    allowlist = channel_turn_session_allowlist(api, kwargs)
    if allowlist is not None and sid not in allowlist:
        return {
            "ok": False,
            "error": "session is not granted to this channel pairing",
            "session_id": sid,
            "messages": [],
        }
    role_filter = str(role or "assistant").strip().lower()
    if role_filter not in {"user", "assistant", "all"}:
        role_filter = "assistant"
    order_norm = str(order or "desc").strip().lower()
    if order_norm not in {"asc", "desc"}:
        order_norm = "desc"
    off = _safe_int(offset, 0, 0, 1_000_000)
    lim = _safe_int(limit, 10, 1, 50)
    char_budget = _safe_int(max_chars, 24000, 1000, 64000)

    payload = api.get_assistant_history(sid)
    if not isinstance(payload, dict) or not payload.get("ok"):
        return {
            "ok": False,
            "error": str((payload or {}).get("error") or "session could not be read"),
            "session_id": sid,
            "messages": [],
        }

    visible: list[tuple[int, dict[str, Any]]] = []
    for message_id, raw in enumerate(payload.get("history") or []):
        if not isinstance(raw, dict):
            continue
        message_role = str(raw.get("role") or "")
        if message_role not in {"user", "assistant"}:
            continue
        if raw.get("hidden") or raw.get("ui_hidden"):
            continue
        if role_filter != "all" and message_role != role_filter:
            continue
        visible.append((message_id, raw))
    if order_norm == "desc":
        visible.reverse()

    total = len(visible)
    selected = visible[off: off + lim]
    rows: list[dict[str, Any]] = []
    used_chars = 0
    content_budget_exhausted = False
    for message_id, raw in selected:
        remaining = char_budget - used_chars
        if remaining <= 0:
            content_budget_exhausted = True
            break
        content = str(raw.get("content") or "")
        truncated = len(content) > remaining
        if truncated:
            content = content[: max(0, remaining - 3)] + "..."
        used_chars += len(content)

        tool_names: list[str] = []
        for tool_call in raw.get("tool_calls") or []:
            if not isinstance(tool_call, dict):
                continue
            name = str((tool_call.get("function") or {}).get("name") or "").strip()
            if name:
                tool_names.append(name)
        for trace in raw.get("tool_trace") or []:
            if not isinstance(trace, dict):
                continue
            name = str(trace.get("name") or "").strip()
            if name and name not in tool_names:
                tool_names.append(name)

        row = {
            "message_id": message_id,
            "role": str(raw.get("role") or ""),
            "timestamp": float(raw.get("timestamp") or 0),
            "content": content,
            "truncated": truncated,
        }
        if tool_names:
            row["tool_names"] = tool_names
        if raw.get("attachments"):
            row["attachment_count"] = len(raw.get("attachments") or [])
        rows.append(row)
        if truncated:
            content_budget_exhausted = True
            break

    returned = len(rows)
    next_offset = off + returned
    return {
        "ok": True,
        "session_id": sid,
        "session_name": str(payload.get("name") or sid),
        "role": role_filter,
        "order": order_norm,
        "offset": off,
        "limit": lim,
        "max_chars": char_budget,
        "total_matching": total,
        "returned": returned,
        "next_offset": next_offset,
        "has_more": next_offset < total,
        "content_budget_exhausted": content_budget_exhausted,
        "messages": rows,
    }


# ---------------------------------------------------------------------------
# Knowledge base — persistent, cross-session AI memory the model itself
# curates. See ``argusai/core/knowledge.py`` for the data model.
# ---------------------------------------------------------------------------

def _kb(api: Any):
    kb = getattr(api, "kb", None)
    if kb is None:
        raise RuntimeError("Knowledge base is not initialised on this Api instance.")
    return kb


def _kb_session_id(api: Any) -> str:
    # ``Api`` stores active assistant sessions; we don't know which one is
    # calling here (the assistant tool dispatch doesn't pass session id) so
    # we leave it empty. The session id is only used for audit / changelog,
    # so an empty string is safe; ``kb_save_for_session`` covers the cases
    # where we DO know the session.
    return ""


def kb_search(api: Any, query: str = "", tags: list[str] | None = None, limit: int = 8,
              include_superseded: bool = False, **kwargs: Any) -> dict[str, Any]:
    """Keyword search across the per-user knowledge base.

    Returns lightweight summaries (id, title, tags, applies_to, confidence,
    updated_at). Use ``kb_read`` to fetch full body when a hit looks
    relevant. ALWAYS run this before ``kb_save`` to avoid duplicates.
    """
    kb = _kb(api)
    results = kb.search(
        str(query or ""),
        tags=list(tags or []),
        limit=_safe_int(limit, 8, 1, 32),
        include_superseded=bool(include_superseded),
    )
    return {
        "query": str(query or ""),
        "tag_filter": list(tags or []),
        "count": len(results),
        "entries": results,
    }


def _truncate_text_field(
    obj: dict[str, Any] | None,
    field: str,
    max_chars: int = 32_768,
    offset: int = 0,
) -> dict[str, Any] | None:
    """Trim a single text field in-place. Adds ``<field>_offset``,
    ``<field>_truncated``, ``<field>_total_chars`` siblings so the
    model can paginate.
    """
    if not isinstance(obj, dict):
        return obj
    body = obj.get(field)
    if not isinstance(body, str):
        return obj
    total = len(body)
    start = max(0, int(offset or 0))
    if start > total:
        start = total
    end = min(total, start + max(0, int(max_chars)))
    obj[field] = body[start:end]
    obj[f"{field}_offset"] = start
    obj[f"{field}_total_chars"] = total
    obj[f"{field}_truncated"] = end < total
    obj[f"{field}_more"] = end < total
    return obj


def kb_read(
    api: Any,
    id: str = "",
    max_chars: int = 32_768,
    offset: int = 0,
    **kwargs: Any,
) -> dict[str, Any]:
    """Read a knowledge entry. Default returns the first 32 KB of the
    ``body`` field; use ``offset`` + ``max_chars`` to paginate large
    entries, or call ``kb_search`` first to make sure you actually need
    the full body.
    """
    kb = _kb(api)
    entry = kb.get(str(id or "").strip())
    if entry is None:
        return {"ok": False, "error": "not_found", "id": str(id or "")}
    entry = dict(entry)
    _truncate_text_field(
        entry,
        "body",
        max_chars=_safe_int(max_chars, 32_768, 256, 200_000),
        offset=_safe_int(offset, 0, 0, 100_000_000),
    )
    return {"ok": True, "entry": entry}


def kb_save(api: Any, title: str = "", body: str = "", tags: list[str] | None = None,
            trigger_terms: list[str] | None = None, applies_to: list[str] | None = None,
            confidence: str = "probable", related: list[str] | None = None,
            task_id: str = "", supersedes: str = "", reason: str = "", **kwargs: Any) -> dict[str, Any]:
    """Distil a new piece of reusable, cross-session knowledge.

    BEFORE calling this, call ``kb_search`` with relevant tags/keywords to
    avoid creating a duplicate of an entry you (or a past session) already
    wrote. If you find a close match, prefer ``kb_update`` or ``kb_supersede``.

    The frontend renders a notification card immediately after this call
    so the user is aware their knowledge base was updated.
    """
    kb = _kb(api)
    clean_title = str(title or "").strip()
    clean_body = str(body or "").strip()
    if not clean_title:
        return {"ok": False, "error": "title is required"}
    if len(clean_body) < 24:
        # Tiny bodies are usually mistakes / placeholders. Refuse gently.
        return {"ok": False, "error": "body is too short (need >= 24 chars of actual content)"}
    # Soft dup-check: surface near-matches in the response so the model can
    # reconsider on next turn if needed. Does NOT block creation.
    near = kb.search(clean_title, tags=list(tags or []), limit=3)
    entry = kb.save(
        title=clean_title,
        body=clean_body,
        tags=list(tags or []),
        trigger_terms=list(trigger_terms or []),
        applies_to=list(applies_to or []),
        confidence=str(confidence or "probable"),
        related=list(related or []),
        task_id=str(task_id or ""),
        session_id=_kb_session_id(api),
        supersedes=str(supersedes or ""),
        reason=str(reason or "AI 主动沉淀"),
    )
    return {
        "ok": True,
        "entry": entry,
        "near_matches": [{"id": n["id"], "title": n["title"], "tags": n["tags"]} for n in near if n["id"] != entry["id"]],
        "notice": (
            "已写入知识库。若 near_matches 命中了你想表达的内容，下一轮可改用 "
            "kb_update 或 kb_supersede 合并。"
        ),
    }


def kb_update(api: Any, id: str = "", title: str | None = None, body: str | None = None,
              tags: list[str] | None = None, trigger_terms: list[str] | None = None,
              applies_to: list[str] | None = None, confidence: str | None = None,
              related: list[str] | None = None, task_id: str | None = None,
              reason: str = "", **kwargs: Any) -> dict[str, Any]:
    """Revise an existing knowledge entry IN-PLACE.

    Bumps ``version`` and appends a changelog row. Use this when you learn
    a refinement (typo, extra caveat, better payload) for an entry you
    already wrote. For structurally different rewrites, use
    ``kb_supersede`` instead so the old entry is preserved for reference.

    Pass only the fields you want to change. ``reason`` is required for
    auditability ("why are you changing this?").
    """
    if not str(reason or "").strip():
        return {"ok": False, "error": "reason is required (briefly: why are you updating?)"}
    kb = _kb(api)
    entry = kb.update(
        str(id or "").strip(),
        title=title,
        body=body,
        tags=tags,
        trigger_terms=trigger_terms,
        applies_to=applies_to,
        confidence=confidence,
        related=related,
        task_id=task_id,
        session_id=_kb_session_id(api),
        reason=str(reason),
    )
    if entry is None:
        return {"ok": False, "error": "not_found_or_trashed", "id": str(id or "")}
    return {"ok": True, "entry": entry}


def kb_supersede(api: Any, old_id: str = "", new_id: str = "", reason: str = "", **kwargs: Any) -> dict[str, Any]:
    """Mark ``old_id`` as replaced by ``new_id``.

    Use when your new entry is a structural rewrite of an existing one
    (different scope, different conclusion). Both entries stay readable
    but ``kb_search`` only returns the new one by default.
    """
    if not old_id or not new_id:
        return {"ok": False, "error": "both old_id and new_id are required"}
    kb = _kb(api)
    ok = kb.supersede(str(old_id), str(new_id), reason=str(reason or ""))
    if not ok:
        return {"ok": False, "error": "one of the entries was not found"}
    return {"ok": True, "old_id": str(old_id), "new_id": str(new_id)}


def kb_delete(api: Any, id: str = "", reason: str = "", **kwargs: Any) -> dict[str, Any]:
    """Soft-delete an entry (moved to ``_trash`` and removed from search)."""
    if not str(reason or "").strip():
        return {"ok": False, "error": "reason is required (briefly: why are you deleting?)"}
    kb = _kb(api)
    ok = kb.delete(str(id or "").strip(), reason=str(reason))
    if not ok:
        return {"ok": False, "error": "not_found", "id": str(id or "")}
    return {"ok": True, "id": str(id), "trashed": True}


def kb_suggest_cleanup(api: Any, min_age_days: int = 30, max_results: int = 20, **kwargs: Any) -> dict[str, Any]:
    """Inspect the trash and propose old entries for permanent removal.

    Strictly **advisory** — this tool only reads from ``_trash/`` and
    returns a ranked list (oldest first) so the AI can ask the user whether
    to call the corresponding UI action. The AI has NO tool capable of
    actually hard-deleting trashed entries; that is intentionally
    reserved for the user via the Knowledge Base UI ("Empty trash" button)
    or by editing the trash directory directly.

    Use this when the user asks "is anything piling up?" or when you
    notice the trash has grown across sessions.
    """
    kb = _kb(api)
    candidates = kb.suggest_cleanup(
        max_results=_safe_int(max_results, 20, 1, 100),
        min_age_days=_safe_int(min_age_days, 30, 0, 3650),
    )
    return {
        "ok": True,
        "count": len(candidates),
        "min_age_days": int(min_age_days),
        "candidates": candidates,
        "notice": (
            "Advisory only — the AI cannot hard-delete trashed entries. "
            "Tell the user how many candidates exist and ask whether to "
            "open the Knowledge Base trash view and click \"Empty trash\"."
        ),
    }


def list_tasks(api: Any, **kwargs: Any) -> list[dict[str, Any]]:
    tasks = api.list_tasks()
    return [
        {
            "id": t.get("id"),
            "name": t.get("name"),
            "target_url": t.get("target_url"),
            "status": t.get("status"),
            "severity": t.get("severity", {}),
            "checks_done": t.get("checks_done"),
            "checks_total": t.get("checks_total"),
            "current_check": t.get("current_check"),
            "created_at": t.get("created_at"),
        }
        for t in tasks
    ]


def get_task_detail(api: Any, task_id: str = "", **kwargs: Any) -> dict[str, Any]:
    task = api.get_task(task_id)
    if not task:
        return {"error": f"Task not found: {task_id}"}
    meta = task.get("meta", {})
    findings = task.get("findings", [])
    sev: dict[str, int] = {}
    for f in findings:
        s = f.get("severity", "info")
        sev[s] = sev.get(s, 0) + 1
    reports = task.get("reports", {})
    order = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}
    return {
        "id": meta.get("id"),
        "name": meta.get("name"),
        "target_url": meta.get("target_url"),
        "status": meta.get("status"),
        "checks": meta.get("checks", []),
        "params": meta.get("params", {}),
        "severity_counts": sev,
        "total_findings": len(findings),
        "top_findings": [
            {"uid": f.get("uid"), "id": f.get("id"), "title": f.get("title"),
             "severity": f.get("severity"), "url": f.get("url"),
             "evidence": _summarize_evidence(f.get("evidence") or {})}
            for f in sorted(findings, key=lambda x: order.get(x.get("severity", "info"), 0), reverse=True)[:10]
        ],
        "event_count": task.get("event_count", 0),
        "is_running": task.get("is_running", False),
        "reports": {"html": reports.get("html"), "markdown": reports.get("md"), "json": reports.get("json")},
    }


def get_task_findings(api: Any, task_id: str = "", severity: str = "", limit: int = 50, **kwargs: Any) -> dict[str, Any]:
    task = api.get_task(task_id)
    if not task:
        return {"error": f"Task not found: {task_id}"}
    limit_n = _safe_int(limit, 50, 1, 500)
    findings = task.get("findings", [])
    if severity:
        findings = [f for f in findings if f.get("severity") == severity]
    findings = findings[:limit_n]
    return {
        "task_id": task_id,
        "total": len(task.get("findings", [])),
        "filtered": len(findings),
        "findings": [
            {"uid": f.get("uid"), "id": f.get("id"), "title": f.get("title"),
             "severity": f.get("severity"), "url": f.get("url"),
             "description": f.get("description", "")[:300], "cwe": f.get("cwe"),
             "evidence": _summarize_evidence(f.get("evidence") or {})}
            for f in findings
        ],
    }


def get_finding_detail(api: Any, task_id: str = "", finding_uid: str = "", **kwargs: Any) -> dict[str, Any]:
    task = api.get_task(task_id)
    if not task:
        return {"error": f"Task not found: {task_id}"}
    for f in task.get("findings", []):
        if f.get("uid") == finding_uid:
            return f
    return {"error": f"Finding not found: {finding_uid}"}


def export_task_report(
    api: Any,
    task_id: str = "",
    out_dir: str = "",
    formats: list[str] | str | None = None,
    overwrite: bool = False,
    create_zip: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    """Export a task's rendered reports to a user-selected directory."""
    from argusai.core.workspace.workspace_export import export_task_report as _export

    task_obj = api.tasks.get(task_id) if getattr(api, "tasks", None) is not None else None
    if not task_obj:
        return {"ok": False, "error": f"task not found: {task_id}"}
    try:
        target, root_kind, root_path = _resolve_session_output_path(api, kwargs, out_dir, default_name=f"reports-{task_id}")
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if isinstance(formats, str):
        selected = [x.strip() for x in formats.replace(";", ",").split(",") if x.strip()]
    else:
        selected = [str(x).strip() for x in (formats or []) if str(x).strip()]
    result = _export(task_obj, target, selected or None, overwrite=bool(overwrite), create_zip=bool(create_zip))
    result["root_kind"] = root_kind
    result["root"] = root_path
    return result


def export_workspace_bundle(
    api: Any,
    out_dir: str = "",
    task_id: str = "",
    title: str = "security-deliverable",
    workflow_md: str = "",
    analysis_md: str = "",
    notes_md: str = "",
    include_reports: bool = True,
    include_sandbox: bool = True,
    include_readme: bool | None = None,
    include_manifest: bool = False,
    overwrite: bool = False,
    max_sandbox_files: int = 200,
    selection_mode: str = "auto",
    sandbox_paths: list[str] | str | None = None,
    create_zip: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    """Export reports, PoC code, reproduction notes and workspace files to a deliverable directory."""
    from pathlib import Path
    from argusai.core.workspace.workspace_export import default_export_dir, export_workspace_bundle as _export_bundle

    task_obj = api.tasks.get(task_id) if task_id and getattr(api, "tasks", None) is not None else None
    try:
        if out_dir and str(out_dir).strip():
            target, root_kind, root_path = _resolve_session_output_path(api, kwargs, out_dir)
        else:
            sandbox_root = Path(_session_sandbox_root(api, kwargs)).resolve()
            target = default_export_dir(sandbox_root / "exports", title)
            root_kind, root_path = "session_sandbox", str(sandbox_root)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    sandbox_root = Path(_session_sandbox_root(api, kwargs)).resolve()
    result = _export_bundle(
        out_dir=target,
        task=task_obj,
        sandbox_root=sandbox_root,
        workflow_md=str(workflow_md or ""),
        analysis_md=str(analysis_md or ""),
        notes_md=str(notes_md or ""),
        include_reports=bool(include_reports),
        include_sandbox=bool(include_sandbox),
        include_readme=(None if include_readme is None else bool(include_readme)),
        include_manifest=bool(include_manifest),
        overwrite=bool(overwrite),
        max_sandbox_files=_safe_int(max_sandbox_files, 200, 1, 1000),
        selection_mode=str(selection_mode or "auto"),
        sandbox_paths=sandbox_paths,
        create_zip=bool(create_zip),
    )
    result["task_id"] = task_id
    result["root_kind"] = root_kind
    result["root"] = root_path
    return result


def _summarize_evidence(evidence: dict[str, Any]) -> dict[str, str]:
    return {
        "payload": str(evidence.get("payload") or "")[:500],
        "signal": str(evidence.get("signal") or "")[:200],
        "template": str(evidence.get("template") or "")[:300],
        "snippet": str(evidence.get("snippet") or "")[:500],
    }


def get_task_events(api: Any, task_id: str = "", limit: int = 20, **kwargs: Any) -> dict[str, Any]:
    resp = api.get_task_events(task_id, 0)
    events = resp.get("events", [])
    limit_n = _safe_int(limit, 20, 1, 500)
    return {"status": resp.get("status"), "total": resp.get("total", 0), "events": events[-limit_n:]}


def wait_for_task(api: Any, task_id: str = "", timeout_seconds: int = 600, poll_interval: float = 1.5, **kwargs: Any) -> dict[str, Any]:
    """Wait for a scan's terminal state or timeout and return its snapshot; timing out does not cancel the scan."""
    import time

    if not task_id:
        return {"error": "task_id is required"}
    timeout_n = _safe_int(timeout_seconds, 600, 1, 3600)
    deadline = time.monotonic() + timeout_n
    started_at = time.monotonic()
    last: dict[str, Any] | None = None
    completed = False
    while time.monotonic() < deadline:
        task = api.get_task(task_id)
        if not task:
            return {"error": f"Task not found: {task_id}"}
        last = task
        status = (task.get("meta") or {}).get("status")
        is_running = bool(task.get("is_running", False))
        if status in {"done", "cancelled", "error"} and not is_running:
            completed = True
            break
        time.sleep(max(0.25, float(poll_interval or 1.5)))

    if not last:
        return {"error": f"Task not found: {task_id}"}
    meta = last.get("meta") or {}
    findings = last.get("findings") or []
    order = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}
    return {
        "id": meta.get("id") or task_id,
        "status": meta.get("status"),
        "completed": completed,
        "is_running": bool(last.get("is_running", False)),
        "progress": meta.get("progress", 0),
        "checks_done": meta.get("checks_done", 0),
        "checks_total": meta.get("checks_total", 0),
        "current_check": meta.get("current_check"),
        "severity_counts": meta.get("severity", {}),
        "total_findings": len(findings),
        "top_findings": [
            {
                "uid": f.get("uid"),
                "id": f.get("id"),
                "title": f.get("title"),
                "severity": f.get("severity"),
                "url": f.get("url"),
                "evidence": _summarize_evidence(f.get("evidence") or {}),
            }
            for f in sorted(findings, key=lambda x: order.get(x.get("severity", "info"), 0), reverse=True)[:10]
        ],
        "reports": last.get("reports") or {},
        "event_count": last.get("event_count", 0),
        "waited_seconds": round(time.monotonic() - started_at, 1),
        "timeout_seconds": timeout_n,
        "timed_out": not completed,
    }


def list_checks(api: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return api.list_checks()


def plan_pentest(api: Any, target_url: str = "", scope: str = "", intensity: str = "balanced", **kwargs: Any) -> dict[str, Any]:
    """Build an authorized penetration-test plan before execution."""
    checks_by_intensity = {
        "safe": ["recon", "headers", "tls", "secrets"],
        "balanced": ["recon", "js_reverse", "headers", "tls", "secrets", "injection", "xss"],
        "active": ["recon", "js_reverse", "headers", "tls", "secrets", "injection", "scanner", "xss", "fuzzer"],
    }
    checks = checks_by_intensity.get(intensity, checks_by_intensity["balanced"])
    scope_list = [s.strip() for s in scope.split(",") if s.strip()] if isinstance(scope, str) else list(scope or [])
    return {
        "target_url": target_url,
        "scope": scope_list,
        "intensity": intensity,
        "checks": checks,
        "risk": "high" if intensity == "active" else ("medium" if intensity == "balanced" else "low"),
        "requires_confirmation": True,
        "recommended_next_action": "create_scan",
    }


def get_proxy_status(api: Any, **kwargs: Any) -> dict[str, Any]:
    return api.get_proxy_status()


def get_proxy_traffic(
    api: Any,
    limit: int = 30,
    resource_kind: str = "",
    host: str = "",
    **kwargs: Any,
) -> list[dict[str, Any]]:
    return api.get_proxy_traffic(0, _safe_int(limit, 30, 1, 500), resource_kind or "", host or "")


# Enough of a body to reason about without flooding the context window; media
# stays out of the tool result entirely (the agent can save the body instead).
_PROXY_DETAIL_TEXT_LIMIT = 48 * 1024


def get_proxy_flow_detail(api: Any, flow_id: int = 0, **kwargs: Any) -> dict[str, Any]:
    return api.get_proxy_flow_detail(
        _safe_int(flow_id, 0, 0, 10_000_000),
        _PROXY_DETAIL_TEXT_LIMIT,
        False,
    )


def get_proxy_ca_info(api: Any, **kwargs: Any) -> dict[str, Any]:
    return api.get_proxy_ca_info()


def install_proxy_ca(api: Any, **kwargs: Any) -> dict[str, Any]:
    return api.install_proxy_ca()


def uninstall_proxy_ca(api: Any, **kwargs: Any) -> dict[str, Any]:
    return api.uninstall_proxy_ca()


def get_proxy_findings(api: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return api.get_proxy_findings()


# Per decoded text returned to the model; the GUI keeps the full plaintext.
_PROXY_TOOL_TEXT_LIMIT = 8 * 1024


def proxy_search_traffic(api: Any, query: str = "", limit: int = 30, **kwargs: Any) -> dict[str, Any]:
    """Filter captured proxy traffic with ArgusAI's field query syntax (see skill proxy-traffic-query)."""
    result = api.proxy.query_traffic(str(query or ""), limit=_safe_int(limit, 30, 1, 200))
    if result.get("ok") and len(result.get("ids") or []) > 200:
        result["ids"] = result["ids"][-200:]
        result["ids_truncated"] = True
    return result


def _trim_decode_item(item: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in item.items() if k not in ("text", "ciphertext_b64", "hex_preview")}
    text = item.get("text")
    if isinstance(text, str):
        out["text"] = text[:_PROXY_TOOL_TEXT_LIMIT]
        out["text_truncated"] = len(text) > _PROXY_TOOL_TEXT_LIMIT
    if item.get("ciphertext_b64"):
        out["ciphertext_b64"] = str(item["ciphertext_b64"])[:2048]
    if item.get("hex_preview"):
        out["hex_preview"] = str(item["hex_preview"])[:512]
    return out


def proxy_decode_flow(api: Any, flow_id: int = 0, **kwargs: Any) -> dict[str, Any]:
    """Auto-decoded layers, ciphertext hints and decryption-rule output for one proxy flow."""
    res = api.get_proxy_flow_decoded(_safe_int(flow_id, 0, 0, 10_000_000))
    if not res.get("ok"):
        return res
    decoded = res.get("decoded") or {}
    out: dict[str, Any] = {"ok": True, "flow_id": res.get("flow_id"), "evicted": res.get("evicted", False)}
    for part in ("request", "response"):
        entry = decoded.get(part) or {}
        out[part] = {
            "items": [_trim_decode_item(i) for i in entry.get("items") or []],
            "ciphertext": [_trim_decode_item(c) for c in entry.get("ciphertext") or []],
        }
    return out


def _coerce_decrypt_rule(rule: Any) -> dict[str, Any]:
    if isinstance(rule, str):
        import json

        try:
            rule = json.loads(rule)
        except json.JSONDecodeError:
            return {}
    return dict(rule) if isinstance(rule, dict) else {}


def _rule_has_script(rule: dict[str, Any]) -> bool:
    return any(str((s or {}).get("op") or "").lower() == "script" for s in rule.get("steps") or [] if isinstance(s, dict))


def _trim_rule_test(res: dict[str, Any]) -> dict[str, Any]:
    items = res.get("items")
    if isinstance(items, dict):
        res = dict(res)
        res["items"] = {part: [_trim_decode_item(i) for i in rows] for part, rows in items.items()}
    return res


def proxy_decrypt_rules_list(api: Any, **kwargs: Any) -> dict[str, Any]:
    """List saved proxy decryption rules (key material masked) and rule load errors."""
    from argusai.core.security.proxy_decrypt import redact_rule

    res = api.get_proxy_decrypt_rules()
    return {"ok": True, "rules": [redact_rule(r) for r in res.get("rules") or []], "errors": res.get("errors") or {}}


def proxy_decrypt_rule_test(api: Any, rule: Any = None, flow_id: int = 0, **kwargs: Any) -> dict[str, Any]:
    """Dry-run a decryption rule on one captured flow without saving it (no script steps)."""
    parsed = _coerce_decrypt_rule(rule)
    if _rule_has_script(parsed):
        return {
            "ok": False,
            "error": "script steps cannot run in proxy_decrypt_rule_test; save with "
                     "proxy_decrypt_script_rule_save (user-confirmed) and pass test_flow_id",
        }
    return _trim_rule_test(api.test_proxy_decrypt_rule(parsed, _safe_int(flow_id, 0, 0, 10_000_000)))


def _save_decrypt_rule(api: Any, rule: dict[str, Any], test_flow_id: int) -> dict[str, Any]:
    from argusai.core.security.proxy_decrypt import redact_rule

    res = api.save_proxy_decrypt_rule(rule)
    if not res.get("ok"):
        return res
    if test_flow_id:
        res["test"] = _trim_rule_test(api.test_proxy_decrypt_rule(res["rule"], test_flow_id))
    res["rule"] = redact_rule(res["rule"])
    return res


def proxy_decrypt_rule_save(api: Any, rule: Any = None, test_flow_id: int = 0, **kwargs: Any) -> dict[str, Any]:
    """Create or update a proxy decryption rule (decode/sym/rsa/decompress/slice steps; keys stored in user settings)."""
    parsed = _coerce_decrypt_rule(rule)
    if _rule_has_script(parsed):
        return {"ok": False, "error": "rules with script steps must be saved via proxy_decrypt_script_rule_save"}
    return _save_decrypt_rule(api, parsed, _safe_int(test_flow_id, 0, 0, 10_000_000))


def proxy_decrypt_script_rule_save(api: Any, rule: Any = None, test_flow_id: int = 0, **kwargs: Any) -> dict[str, Any]:
    """Create or update a proxy decryption rule that runs JS script steps in managed Node (always user-confirmed)."""
    return _save_decrypt_rule(api, _coerce_decrypt_rule(rule), _safe_int(test_flow_id, 0, 0, 10_000_000))


def proxy_decrypt_rule_delete(api: Any, rule_id: str = "", **kwargs: Any) -> dict[str, Any]:
    """Delete a saved proxy decryption rule by id."""
    return api.delete_proxy_decrypt_rule(str(rule_id or ""))


def _coerce_rewrite_rule(rule: Any) -> dict[str, Any]:
    import json as _json

    if isinstance(rule, str):
        try:
            rule = _json.loads(rule or "{}")
        except Exception:
            return {}
    return rule if isinstance(rule, dict) else {}


def _trim_rewrite_test(result: dict[str, Any]) -> dict[str, Any]:
    for part in ("request", "response"):
        block = result.get(part)
        if isinstance(block, dict) and isinstance(block.get("body_preview"), str):
            block["body_preview"] = block["body_preview"][:_PROXY_TOOL_TEXT_LIMIT]
    return result


def proxy_rewrite_rules_list(api: Any, **kwargs: Any) -> dict[str, Any]:
    """List saved active-rewrite rules (secret-looking header values masked) and load errors."""
    from argusai.core.security.proxy_rewrite import redact_rule

    res = api.get_proxy_rewrite_rules()
    return {
        "ok": True,
        "active": res.get("active", False),
        "rules": [redact_rule(r) for r in res.get("rules") or []],
        "errors": res.get("errors") or {},
    }


def proxy_rewrite_rule_test(api: Any, rule: Any = None, flow_id: int = 0, **kwargs: Any) -> dict[str, Any]:
    """Dry-run an active-rewrite rule against one captured flow without touching live traffic."""
    return _trim_rewrite_test(api.test_proxy_rewrite_rule(_coerce_rewrite_rule(rule), _safe_int(flow_id, 0, 0, 10_000_000)))


def proxy_rewrite_rule_save(api: Any, rule: Any = None, test_flow_id: int = 0, **kwargs: Any) -> dict[str, Any]:
    """Create or update an active-rewrite rule that MODIFIES LIVE TRAFFIC (always user-confirmed).

    Actions: set_header/remove_header/set_query/remove_query/set_method/replace_body/short_circuit
    on requests; set_header/remove_header/set_status/replace_body on responses. Match uses the
    proxy-traffic-query syntax. See skill proxy-rewrite-workflow.
    """
    from argusai.core.security.proxy_rewrite import redact_rule

    res = api.save_proxy_rewrite_rule(_coerce_rewrite_rule(rule))
    if not res.get("ok"):
        return res
    test_id = _safe_int(test_flow_id, 0, 0, 10_000_000)
    if test_id:
        res["test"] = _trim_rewrite_test(api.test_proxy_rewrite_rule(res["rule"], test_id))
    res["rule"] = redact_rule(res["rule"])
    return res


def proxy_rewrite_rule_delete(api: Any, rule_id: str = "", **kwargs: Any) -> dict[str, Any]:
    """Delete a saved active-rewrite rule by id."""
    return api.delete_proxy_rewrite_rule(str(rule_id or ""))


def proxy_breakpoints_list(api: Any, **kwargs: Any) -> dict[str, Any]:
    """List requests currently parked at an interactive breakpoint (awaiting edit/forward/drop).

    Each entry has id, method, url, host, headers and body_text. Resolve one with
    proxy_breakpoint_resolve. Parked requests auto-forward after ~2 minutes.
    """
    return api.list_proxy_breakpoints()


def proxy_breakpoint_resolve(
    api: Any, pause_id: str = "", action: str = "forward", edits: Any = None, **kwargs: Any
) -> dict[str, Any]:
    """Resolve a parked request: forward it (optionally edited) or drop it.

    ``action`` = "forward" | "drop". ``edits`` (optional, forward only) may set
    ``method``, ``url``, ``headers`` ([[name, value], …]) and ``body_text``; absent
    fields keep the original. This acts on one live, in-flight request.
    """
    payload = edits if isinstance(edits, dict) else None
    return api.resolve_proxy_breakpoint(str(pause_id or ""), str(action or "forward"), payload)


def proxy_breakpoint_config(
    api: Any,
    enabled: bool = True,
    url_contains: str = "",
    host_contains: str = "",
    methods: Any = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Enable/disable interactive request breakpoints and set which requests to catch.

    Matching requests are PARKED until resolved (so turning this on will hold live
    traffic). Narrow it with url_contains / host_contains / methods to avoid parking
    everything. Pass enabled=false to turn it off.
    """
    method_list = methods if isinstance(methods, list) else ([methods] if methods else [])
    return api.set_proxy_breakpoint_config({
        "enabled": bool(enabled),
        "url_contains": str(url_contains or ""),
        "host_contains": str(host_contains or ""),
        "methods": [str(m) for m in method_list if str(m).strip()],
    })


def export_proxy_har(
    api: Any,
    since: int = 0,
    limit: int = 500,
    path: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    return api.export_proxy_har(_safe_int(since, 0, 0, 10_000_000), _safe_int(limit, 500, 1, 5000), path or "")


def save_proxy_flow_body(api: Any, flow_id: int = 0, part: str = "response", **kwargs: Any) -> dict[str, Any]:
    return api.save_proxy_flow_body(_safe_int(flow_id, 0, 0, 10_000_000), part or "response")


def open_proxy_exports_dir(api: Any, **kwargs: Any) -> dict[str, Any]:
    return api.open_proxy_exports_dir()


def open_proxy_captures_dir(api: Any, **kwargs: Any) -> dict[str, Any]:
    return api.open_proxy_captures_dir()


def _deny_if_team_not_in_channel_allowlist(
    api: Any,
    team_id: str,
    kwargs: dict[str, Any],
    **extra: Any,
) -> dict[str, Any] | None:
    """Reject restricted channel turns from accessing unauthorized standing teams."""
    allowlist = channel_turn_session_allowlist(api, kwargs)
    if allowlist is None:
        return None
    from argusai.core.assistant.team_room import LEAD_SESSION_PREFIX, validate_team_id

    raw = str(team_id or "").strip().lower()
    try:
        tid = validate_team_id(raw)
    except ValueError:
        return {
            "ok": False,
            "error": "team is not granted to this channel pairing",
            "team_id": raw,
            **extra,
        }
    if f"{LEAD_SESSION_PREFIX}{tid}" not in allowlist:
        return {
            "ok": False,
            "error": "team is not granted to this channel pairing",
            "team_id": tid,
            **extra,
        }
    return None


def team_list(api: Any, **kwargs: Any) -> dict[str, Any]:
    """List standing (global, cross-session) Agent Teams and their live status.

    Each team has team_id, name, objective, status summary, and members_preview.
    Use team_get(team_id) for the full member roster, or team_add_member to grow one.
    """
    allowlist = channel_turn_session_allowlist(api, kwargs)
    res = api.list_teams()
    if allowlist is None or not isinstance(res, dict):
        return res
    teams = res.get("teams")
    if isinstance(teams, list):
        from argusai.core.assistant.team_room import LEAD_SESSION_PREFIX

        filtered = [
            t
            for t in teams
            if isinstance(t, dict)
            and f"{LEAD_SESSION_PREFIX}{str(t.get('team_id') or '').strip().lower()}" in allowlist
        ]
        return {**res, "teams": filtered}
    return res


def team_get(api: Any, team_id: str = "", **kwargs: Any) -> dict[str, Any]:
    """Read a standing team's roster/statuses; member completed means its turn ended, not that the team objective is met."""
    denied = _deny_if_team_not_in_channel_allowlist(api, team_id, kwargs)
    if denied is not None:
        return denied
    return api.get_team(str(team_id or ""))


def team_chat_get(
    api: Any,
    team_id: str = "",
    since_seq: int = 0,
    since_ts: float = 0,
    limit: int = 0,
    **kwargs: Any,
) -> dict[str, Any]:
    """Read the merged chronological group chat for every member in one standing team."""
    denied = _deny_if_team_not_in_channel_allowlist(api, team_id, kwargs, messages=[])
    if denied is not None:
        return denied
    tid = str(team_id or "")
    seq = _safe_int(since_seq, 0, 0, 100_000_000)
    try:
        ts = max(0.0, float(since_ts or 0))
    except (TypeError, ValueError):
        ts = 0.0
    lim = _safe_int(limit, 0, 0, 1000)
    get_fn = api.get_team_chat
    try:
        sig = inspect.signature(get_fn)
    except (TypeError, ValueError):
        sig = None
    if sig is not None:
        params = sig.parameters
        has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        extra: dict[str, Any] = {}
        if has_var_kw or "since_ts" in params:
            extra["since_ts"] = ts
        if has_var_kw or "limit" in params:
            extra["limit"] = lim
        if has_var_kw or "since_seq" in params:
            extra["since_seq"] = seq
        return get_fn(tid, **extra)
    return get_fn(tid, since_ts=ts, limit=lim, since_seq=seq)


def team_message_send(
    api: Any,
    team_id: str = "",
    message: str = "",
    agent_ids: list[str] | None = None,
    visibility: str = "group",
    allow_web_search: bool | None = None,
    reply_to: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    """Send one group-chat command to all team members or selected agent_ids."""
    denied = _deny_if_team_not_in_channel_allowlist(api, team_id, kwargs)
    if denied is not None:
        return denied
    send_fn = api.send_team_message
    extra: dict[str, Any] = {}
    if allow_web_search is not None:
        extra["options"] = {"allow_web_search": bool(allow_web_search)}
    reply_to_s = str(reply_to or "").strip()
    if reply_to_s:
        extra["reply_to"] = reply_to_s
    if extra:
        try:
            sig = inspect.signature(send_fn)
            params = sig.parameters
            has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
            extra = {k: v for k, v in extra.items() if has_var_kw or k in params}
        except (TypeError, ValueError):
            pass
    return send_fn(
        str(team_id or ""),
        str(message or ""),
        agent_ids if isinstance(agent_ids, list) else None,
        str(visibility or "group"),
        **extra,
    )


def team_create(
    api: Any, name: str = "", objective: str = "", preset: str = "", **kwargs: Any
) -> dict[str, Any]:
    """Create a standing Agent Team (persists across chats; shown in the Team menu).

    Optional preset='web_audit'|'recon_sweep'|'reverse_triage' auto-spawns the
    built-in squad (falling back to the team name when objective is omitted).
    Returns the new team with its team_id.
    """
    if channel_turn_session_allowlist(api, kwargs) is not None:
        return {"ok": False, "error": "cannot create a standing team from a restricted channel turn"}
    return api.create_team(
        {"name": str(name or ""), "objective": str(objective or ""), "preset": str(preset or "")}
    )


def team_update(
    api: Any, team_id: str = "", name: str = "", objective: str = "", **kwargs: Any
) -> dict[str, Any]:
    """Rename a standing Agent Team or update its objective."""
    denied = _deny_if_team_not_in_channel_allowlist(api, team_id, kwargs)
    if denied is not None:
        return denied
    patch: dict[str, Any] = {}
    if str(name or "").strip():
        patch["name"] = str(name).strip()
    if objective is not None and str(objective) != "":
        patch["objective"] = str(objective)
    return api.update_team(str(team_id or ""), patch)


def team_delete(api: Any, team_id: str = "", **kwargs: Any) -> dict[str, Any]:
    """Permanently delete a standing Agent Team and stop all its member Agents."""
    denied = _deny_if_team_not_in_channel_allowlist(api, team_id, kwargs)
    if denied is not None:
        return denied
    return api.delete_team(str(team_id or ""))


_VALID_TEAM_APPROVAL_MODES = frozenset({"", "manual", "leader_auto"})


def team_add_member(
    api: Any,
    team_id: str = "",
    role: str = "",
    objective: str = "",
    context: str = "",
    expected_output: str = "",
    permission: str = "",
    requested_tools: list[str] | None = None,
    model: str | None = None,
    approval_mode: str = "leader_auto",
    allow_web_search: bool = True,
    backend: str = "native",
    runtime_id: str = "",
    use_worktree: bool = False,
    scope_ref: str = "",
    confirm_high_risk: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    """Recruit one member into a standing team. The member waits for the first command.

    permission='readonly' (safe default) or 'scoped' (then requested_tools is the
    exact tool whitelist). Members are leaves — they cannot recruit further Agents.
    """
    denied = _deny_if_team_not_in_channel_allowlist(api, team_id, kwargs)
    if denied is not None:
        return denied
    backend_norm = str(backend or "native").strip().lower()
    if backend_norm == "native" and bool(use_worktree):
        return {
            "ok": False,
            "error": (
                "use_worktree is supported only when backend='acp'; "
                "set backend='acp' with a runtime_id or pass use_worktree=False."
            ),
        }
    approval_mode_norm = str(approval_mode or "").lower()
    if approval_mode_norm not in _VALID_TEAM_APPROVAL_MODES:
        return {
            "ok": False,
            "error": (
                f"invalid approval_mode: {approval_mode!r} "
                "(expected 'manual' or 'leader_auto')"
            ),
        }
    payload: dict[str, Any] = {
        "role": str(role or ""),
        "objective": str(objective or ""),
        "context": str(context or ""),
        "expected_output": str(expected_output or ""),
        "permission": str(permission or "readonly"),
        "requested_tools": requested_tools if isinstance(requested_tools, list) else [],
        "model": str(model or ""),
        "approval_mode": approval_mode_norm or "leader_auto",
        "allow_web_search": bool(allow_web_search),
        "backend": backend_norm,
        "runtime_id": str(runtime_id or "").strip(),
        "use_worktree": bool(use_worktree),
        "scope_ref": str(scope_ref or "").strip(),
    }
    if confirm_high_risk:
        payload["confirm_high_risk"] = True
    return api.add_team_member(str(team_id or ""), payload)


def team_member_get(
    api: Any, team_id: str = "", agent_id: str = "", **kwargs: Any
) -> dict[str, Any]:
    """Read one standing-team member's status, summary, events, and conversation history."""
    denied = _deny_if_team_not_in_channel_allowlist(api, team_id, kwargs)
    if denied is not None:
        return denied
    return api.get_team_member(str(team_id or ""), str(agent_id or ""))


def team_member_update(
    api: Any,
    team_id: str = "",
    agent_id: str = "",
    role: str = "",
    objective: str = "",
    context: str | None = None,
    expected_output: str | None = None,
    scope_ref: str | None = None,
    permission: str = "",
    requested_tools: list[str] | None = None,
    model: str | None = None,
    clear_model: bool = False,
    approval_mode: str = "",
    allow_web_search: bool | None = None,
    confirm_high_risk: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    """Edit one standing-team member's assignment, capability projection, and model."""
    denied = _deny_if_team_not_in_channel_allowlist(api, team_id, kwargs)
    if denied is not None:
        return denied
    patch: dict[str, Any] = {}
    if str(role or "").strip():
        patch["role"] = str(role).strip()
    if str(objective or "").strip():
        patch["objective"] = str(objective).strip()
    if context is not None:
        patch["context"] = str(context)
    if expected_output is not None:
        patch["expected_output"] = str(expected_output)
    if scope_ref is not None:
        patch["scope_ref"] = str(scope_ref).strip()
    if str(permission or "").strip():
        patch["permission"] = str(permission).strip()
    if requested_tools is not None:
        patch["requested_tools"] = requested_tools if isinstance(requested_tools, list) else []
    if clear_model:
        patch["model"] = ""
    elif model is not None and str(model).strip() != "":
        patch["model"] = str(model)
    approval_mode_norm = str(approval_mode or "").lower()
    if approval_mode_norm not in _VALID_TEAM_APPROVAL_MODES:
        return {
            "ok": False,
            "error": (
                f"invalid approval_mode: {approval_mode!r} "
                "(expected '', 'manual', or 'leader_auto')"
            ),
        }
    if approval_mode_norm:
        patch["approval_mode"] = approval_mode_norm
    if allow_web_search is not None:
        patch["allow_web_search"] = bool(allow_web_search)
    if confirm_high_risk:
        patch["confirm_high_risk"] = True
    return api.update_team_member(str(team_id or ""), str(agent_id or ""), patch)


def team_member_send_input(
    api: Any,
    team_id: str = "",
    agent_id: str = "",
    message: str = "",
    resume: bool = True,
    **kwargs: Any,
) -> dict[str, Any]:
    """Command or steer a standing-team member Agent.

    If the member is running/queued, injects ``message`` at its next safe boundary;
    if paused/completed/failed and ``resume=True``, wakes and resumes the member
    with ``message`` as its new instruction.
    """
    denied = _deny_if_team_not_in_channel_allowlist(api, team_id, kwargs)
    if denied is not None:
        return denied
    tid = str(team_id or "")
    aid = str(agent_id or "")
    msg = str(message or "").strip()
    if not msg:
        return {"ok": False, "error": "message is required"}
    info = api.get_team_member(tid, aid)
    status = str(info.get("status") or "") if isinstance(info, dict) else ""
    if status in {"running", "queued"}:
        return api.send_team_member_input(tid, aid, msg)
    if resume:
        return api.resume_team_member(tid, aid, msg)
    return api.send_team_member_input(tid, aid, msg)


def team_member_control(
    api: Any,
    team_id: str = "",
    agent_id: str = "",
    action: str = "pause",
    message: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    """Manage a standing-team member's lifecycle: action='pause'|'resume'|'close'|'delete'."""
    denied = _deny_if_team_not_in_channel_allowlist(api, team_id, kwargs)
    if denied is not None:
        return denied
    tid = str(team_id or "")
    aid = str(agent_id or "")
    act = str(action or "pause").strip().lower()
    if act == "pause":
        return api.pause_team_member(tid, aid)
    if act == "resume":
        return api.resume_team_member(tid, aid, str(message or "继续"))
    if act in {"close", "stop"}:
        return api.close_team_member(tid, aid)
    if act in {"delete", "remove"}:
        return api.delete_team_member(tid, aid)
    return {"ok": False, "error": f"unknown action: {act} (expected pause|resume|close|delete)"}


def _resolve_team_id(api: Any, team_id: str = "", kwargs: dict[str, Any] | None = None) -> str:
    """Resolve an explicit ``team_id`` or fall back to ``team-<id>`` session context."""
    from argusai.core.assistant.team_room import LEAD_SESSION_PREFIX, validate_team_id

    raw_team_id = str(team_id or "").strip()
    ctx = kwargs if isinstance(kwargs, dict) else {}
    sess_objs: list[Any] = []
    active_sess: Any = None
    try:
        from argusai.core.assistant.tools import tool_session_obj_override

        active_sess = tool_session_obj_override.get()
        if active_sess is not None:
            sess_objs.append(active_sess)
    except Exception:
        pass
    ctx_sess = ctx.get("_session")
    if ctx_sess is not None:
        sess_objs.append(ctx_sess)

    parent_candidates: list[str] = []
    session_candidates: list[str] = []
    is_child_depth = False
    for sess in sess_objs:
        if sess is None:
            continue
        reg = getattr(sess, "registry", None)
        reg_sid = str(getattr(reg, "session_id", "") or "").strip()
        if reg_sid:
            session_candidates.append(reg_sid)
        parent_candidates.append(str(getattr(sess, "_parent_session_id", "") or "").strip())
        parent_candidates.append(str(getattr(sess, "parent_session_id", "") or "").strip())
        parent_candidates.append(str(getattr(reg, "_parent_session_id", "") or "").strip())
        try:
            if int(getattr(sess, "_subagent_depth", 0) or 0) > 0:
                is_child_depth = True
        except (TypeError, ValueError):
            pass

    active_is_non_team_child = False
    if active_sess is not None and is_child_depth:
        active_reg = getattr(active_sess, "registry", None)
        active_parents = [
            str(getattr(active_sess, "_parent_session_id", "") or "").strip(),
            str(getattr(active_sess, "parent_session_id", "") or "").strip(),
            str(getattr(active_reg, "_parent_session_id", "") or "").strip(),
        ]
        active_reg_sid = str(getattr(active_reg, "session_id", "") or "").strip()
        if not any(p.startswith(LEAD_SESSION_PREFIX) for p in active_parents if p) and not active_reg_sid.startswith(LEAD_SESSION_PREFIX):
            active_is_non_team_child = True

    if not active_is_non_team_child:
        parent_candidates.append(str(ctx.get("_parent_session_id") or "").strip())
    session_candidates.extend([
        str(ctx.get("_session_id") or "").strip(),
        str(ctx.get("session_id") or "").strip(),
    ])

    bound_team_id = ""
    has_non_team_parent = False
    for psid in parent_candidates:
        if not psid:
            continue
        if psid.startswith(LEAD_SESSION_PREFIX):
            try:
                bound_team_id = validate_team_id(psid[len(LEAD_SESSION_PREFIX):])
                break
            except ValueError:
                continue
        else:
            has_non_team_parent = True
            break

    if not bound_team_id and (
        has_non_team_parent
        or (
            is_child_depth
            and not any(s.startswith(LEAD_SESSION_PREFIX) for s in session_candidates if s)
        )
    ):
        raise ValueError("non-team child session cannot access team coordination tools")

    if raw_team_id:
        explicit_tid = validate_team_id(raw_team_id)
        if bound_team_id and explicit_tid != bound_team_id:
            raise ValueError("cannot access another team from this member session")
        return explicit_tid

    if bound_team_id:
        return bound_team_id

    for sid in session_candidates:
        if sid.startswith(LEAD_SESSION_PREFIX):
            try:
                return validate_team_id(sid[len(LEAD_SESSION_PREFIX):])
            except ValueError:
                continue
    raise ValueError("team_id is required (no team-<id> session context found)")


def _get_team_room_store(api: Any) -> Any | None:
    return getattr(api, "_team_room_store", None)


def _get_team_roster(api: Any, team_id: str) -> list[dict[str, Any]]:
    last_error: Exception | None = None
    get_team_fn = getattr(api, "get_team", None)
    if callable(get_team_fn):
        try:
            res = get_team_fn(team_id)
        except Exception as exc:
            last_error = exc
        else:
            if isinstance(res, dict) and res.get("ok") and isinstance(res.get("team"), dict):
                members = res["team"].get("members")
                if isinstance(members, list):
                    return [m for m in members if isinstance(m, dict)]
            err_msg = (
                str(res.get("error") or "failed to load team roster")
                if isinstance(res, dict)
                else "invalid team roster response"
            )
            last_error = RuntimeError(err_msg)
    team_mgr_fn = getattr(api, "_team_manager", None)
    if callable(team_mgr_fn):
        try:
            res = team_mgr_fn(team_id).list()
        except Exception as exc:
            last_error = exc
        else:
            if isinstance(res, dict) and isinstance(res.get("agents"), list):
                return [m for m in res["agents"] if isinstance(m, dict)]
            last_error = RuntimeError("invalid team roster response")
    if last_error is not None:
        raise RuntimeError(f"failed to load team roster: {last_error}") from last_error
    return []


def _active_roster_members(roster: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [m for m in roster if str(m.get("status") or "").strip().lower() != "closed"]


def _match_members_by_role(roster: list[dict[str, Any]], role_name: str) -> list[dict[str, Any]]:
    target = str(role_name or "").strip().lstrip("@").lower()
    if not target:
        return []
    return [
        m for m in _active_roster_members(roster)
        if str(m.get("role") or "").strip().lower() == target
    ]


def _resolve_caller_identity(
    roster: list[dict[str, Any]],
    role_name: str,
    kwargs: dict[str, Any],
) -> tuple[str, str]:
    injected_agent_id = str(kwargs.get("_agent_id") or "").strip()
    injected_role = str(kwargs.get("_role_name") or "").strip().lstrip("@")
    injected_sid = str(kwargs.get("_session_id") or "").strip()
    has_runtime_identity = bool(injected_agent_id or injected_sid)

    active = _active_roster_members(roster)
    agent_id = injected_agent_id
    role = injected_role or str(role_name or "").strip().lstrip("@")

    # Prefer runtime-injected session identity before any model-supplied argument.
    if not agent_id and injected_sid:
        match = next(
            (
                m for m in active
                if injected_sid in {str(m.get("child_session_id") or ""), str(m.get("agent_id") or "")}
            ),
            None,
        )
        if match is not None:
            agent_id = str(match.get("agent_id") or "").strip()
            if not injected_role:
                role = str(match.get("role") or role).strip()

    # Ignore model-supplied agent_id whenever runtime identity is injected.
    if not agent_id and not has_runtime_identity:
        agent_id = str(kwargs.get("agent_id") or "").strip()

    if agent_id and not role:
        match = next((m for m in active if str(m.get("agent_id") or "") == agent_id), None)
        if match is not None:
            role = str(match.get("role") or "").strip()
    elif agent_id and injected_role:
        role = injected_role

    if not agent_id and not injected_agent_id and role:
        matches = _match_members_by_role(roster, role)
        if matches:
            agent_id = str(matches[0].get("agent_id") or "").strip()
            role = str(matches[0].get("role") or role).strip()

    return agent_id, role


def _normalize_string_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _notify_team_changed(api: Any, team_id: str, event_kind: str = "updated") -> None:
    notifier = getattr(api, "notify_team_changed_for_session", None)
    if callable(notifier):
        try:
            from argusai.core.assistant.team_room import lead_session_id

            sid = lead_session_id(team_id)
            try:
                sig = inspect.signature(notifier)
            except (TypeError, ValueError):
                sig = None
            if sig is not None:
                params = sig.parameters
                if "event_kind" in params or any(
                    p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
                ):
                    notifier(sid, event_kind=event_kind)
                else:
                    notifier(sid)
            else:
                notifier(sid, event_kind=event_kind)
        except Exception:
            pass


def team_task_list(api: Any, team_id: str = "", **kwargs: Any) -> dict[str, Any]:
    """List shared task-board items (with computed blocked_by dependencies) for a standing team."""
    try:
        tid = _resolve_team_id(api, team_id, kwargs)
        denied = _deny_if_team_not_in_channel_allowlist(api, tid, kwargs, tasks=[])
        if denied is not None:
            return denied
        list_fn = getattr(api, "list_team_tasks", None)
        if callable(list_fn):
            res = list_fn(tid)
            if isinstance(res, dict):
                return res if "ok" in res else {"ok": True, "team_id": tid, **res}
            if isinstance(res, list):
                return {"ok": True, "team_id": tid, "tasks": res}
        store = _get_team_room_store(api)
        if store is None:
            return {"ok": False, "error": "team room store unavailable", "tasks": []}
        return {"ok": True, "team_id": tid, "tasks": store.list_tasks(tid)}
    except (FileNotFoundError, ValueError, OSError) as exc:
        return {"ok": False, "error": str(exc), "tasks": []}


def team_task_create(
    api: Any,
    team_id: str = "",
    title: str = "",
    description: str = "",
    owner_role: str = "",
    depends_on: list[str] | None = None,
    acceptance_criteria: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    """Create a task on a standing team's shared task board."""
    clean_title = str(title or "").strip()
    if not clean_title:
        return {"ok": False, "error": "title is required"}
    try:
        tid = _resolve_team_id(api, team_id, kwargs)
        denied = _deny_if_team_not_in_channel_allowlist(api, tid, kwargs)
        if denied is not None:
            return denied
        clean_owner_role = str(owner_role or "").strip().lstrip("@")
        owner_agent_id = ""
        if clean_owner_role:
            matches = _match_members_by_role(_get_team_roster(api, tid), clean_owner_role)
            if matches:
                owner_agent_id = str(matches[0].get("agent_id") or "").strip()
                clean_owner_role = str(matches[0].get("role") or clean_owner_role).strip()
        payload: dict[str, Any] = {
            "title": clean_title,
            "description": str(description or "").strip(),
            "owner_agent_id": owner_agent_id,
            "owner_role": clean_owner_role,
            "depends_on": _normalize_string_list(depends_on),
            "acceptance_criteria": str(acceptance_criteria or "").strip(),
        }
        upsert_fn = getattr(api, "upsert_team_task", None)
        if callable(upsert_fn):
            res = upsert_fn(tid, payload)
            if isinstance(res, dict):
                return res if "ok" in res else {"ok": True, "team_id": tid, "task": res}
        store = _get_team_room_store(api)
        if store is None:
            return {"ok": False, "error": "team room store unavailable"}
        task = store.create_task(tid, **payload)
        _notify_team_changed(api, tid, event_kind="updated")
        return {"ok": True, "team_id": tid, "task": task}
    except (FileNotFoundError, ValueError, OSError, RuntimeError) as exc:
        return {"ok": False, "error": str(exc)}


def team_task_claim(
    api: Any,
    team_id: str = "",
    task_id: str = "",
    role_name: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    """Claim an unblocked task on a standing team's shared task board."""
    clean_task_id = str(task_id or "").strip()
    if not clean_task_id:
        return {"ok": False, "error": "task_id is required"}
    try:
        tid = _resolve_team_id(api, team_id, kwargs)
        denied = _deny_if_team_not_in_channel_allowlist(api, tid, kwargs)
        if denied is not None:
            return denied
        roster = _get_team_roster(api, tid)
        agent_id, resolved_role = _resolve_caller_identity(roster, role_name, kwargs)
        if not agent_id:
            if resolved_role:
                return {
                    "ok": False,
                    "error": f"no matching active team member for role: {resolved_role}",
                }
            return {"ok": False, "error": "agent_id or role_name is required to claim a task"}
        upsert_fn = getattr(api, "upsert_team_task", None)
        if callable(upsert_fn):
            res = upsert_fn(
                tid,
                {
                    "id": clean_task_id,
                    "action": "claim",
                    "agent_id": agent_id,
                    "role_name": resolved_role,
                },
            )
            if isinstance(res, dict):
                return res if "ok" in res else {"ok": True, "team_id": tid, "task": res}
        store = _get_team_room_store(api)
        if store is None:
            return {"ok": False, "error": "team room store unavailable"}
        task = store.claim_task(tid, clean_task_id, agent_id=agent_id, role_name=resolved_role)
        _notify_team_changed(api, tid, event_kind="updated")
        return {"ok": True, "team_id": tid, "task": task}
    except (FileNotFoundError, KeyError, ValueError, OSError, RuntimeError) as exc:
        return {"ok": False, "error": str(exc)}


def team_task_update(
    api: Any,
    team_id: str = "",
    task_id: str = "",
    status: str = "",
    result_summary: str = "",
    owner_role: str = "",
    depends_on: list[str] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Update status, result_summary, owner_role, or depends_on for a standing-team task."""
    clean_task_id = str(task_id or "").strip()
    if not clean_task_id:
        return {"ok": False, "error": "task_id is required"}
    try:
        tid = _resolve_team_id(api, team_id, kwargs)
        denied = _deny_if_team_not_in_channel_allowlist(api, tid, kwargs)
        if denied is not None:
            return denied
        patch: dict[str, Any] = {}
        clean_status = str(status or "").strip().lower()
        if clean_status:
            patch["status"] = clean_status
        clean_summary = str(result_summary or "").strip()
        if clean_summary:
            patch["result_summary"] = clean_summary
        clean_owner_role = str(owner_role or "").strip().lstrip("@")
        if clean_owner_role:
            matches = _match_members_by_role(_get_team_roster(api, tid), clean_owner_role)
            if matches:
                patch["owner_agent_id"] = str(matches[0].get("agent_id") or "").strip()
                patch["owner_role"] = str(matches[0].get("role") or clean_owner_role).strip()
            else:
                patch["owner_agent_id"] = ""
                patch["owner_role"] = clean_owner_role
        if depends_on is not None:
            patch["depends_on"] = _normalize_string_list(depends_on)
        if not patch:
            return {"ok": False, "error": "at least one field to update is required"}
        upsert_fn = getattr(api, "upsert_team_task", None)
        if callable(upsert_fn):
            res = upsert_fn(tid, {"id": clean_task_id, **patch})
            if isinstance(res, dict):
                return res if "ok" in res else {"ok": True, "team_id": tid, "task": res}
        store = _get_team_room_store(api)
        if store is None:
            return {"ok": False, "error": "team room store unavailable"}
        task = store.update_task(tid, clean_task_id, patch)
        _notify_team_changed(api, tid, event_kind="updated")
        return {"ok": True, "team_id": tid, "task": task}
    except (FileNotFoundError, KeyError, ValueError, OSError, RuntimeError) as exc:
        return {"ok": False, "error": str(exc)}


def team_task_delete(
    api: Any,
    team_id: str = "",
    task_id: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    """Delete a task from a standing team's shared task board and strip deleted dependency refs."""
    clean_task_id = str(task_id or "").strip()
    if not clean_task_id:
        return {"ok": False, "error": "task_id is required", "deleted": False, "tasks": []}
    try:
        tid = _resolve_team_id(api, team_id, kwargs)
        denied = _deny_if_team_not_in_channel_allowlist(api, tid, kwargs, deleted=False, tasks=[])
        if denied is not None:
            return denied
        delete_fn = getattr(api, "delete_team_task", None)
        if callable(delete_fn):
            res = delete_fn(tid, clean_task_id)
            if isinstance(res, dict):
                return res if "ok" in res else {"ok": True, "team_id": tid, **res}
        store = _get_team_room_store(api)
        if store is None:
            return {"ok": False, "error": "team room store unavailable", "deleted": False, "tasks": []}
        deleted = store.delete_task(tid, clean_task_id)
        tasks = store.list_tasks(tid)
        _notify_team_changed(api, tid, event_kind="updated")
        return {"ok": True, "team_id": tid, "deleted": deleted, "tasks": tasks}
    except (FileNotFoundError, KeyError, ValueError, OSError) as exc:
        return {"ok": False, "error": str(exc), "deleted": False, "tasks": []}


def team_resume_routing(
    api: Any,
    team_id: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    """Reset a standing team's Team Room hop-count breaker after team_loop_capped."""
    try:
        tid = _resolve_team_id(api, team_id, kwargs)
        denied = _deny_if_team_not_in_channel_allowlist(api, tid, kwargs)
        if denied is not None:
            return denied
        resume_fn = getattr(api, "resume_team_routing", None)
        if callable(resume_fn):
            res = resume_fn(tid)
            if isinstance(res, dict):
                return res if "ok" in res else {"ok": True, "team_id": tid, **res}
        store = _get_team_room_store(api)
        if store is None:
            return {"ok": False, "error": "team room store unavailable"}
        counts = store.reset_routing_breaker(tid)
        _notify_team_changed(api, tid, event_kind="updated")
        return {"ok": True, "team_id": tid, "member_hop_counts": counts}
    except (FileNotFoundError, ValueError, OSError) as exc:
        return {"ok": False, "error": str(exc)}


def team_handoff(
    api: Any,
    team_id: str = "",
    to_role: str = "",
    summary: str = "",
    task_id: str = "",
    task_status: str = "",
    evidence_refs: list[Any] | None = None,
    artifacts: list[Any] | None = None,
    findings: list[Any] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Record structured handoff evidence in the team ledger and notify only the target role."""
    clean_to_role = str(to_role or "").strip().lstrip("@")
    clean_summary = str(summary or "").strip()
    if not clean_to_role:
        return {"ok": False, "error": "to_role is required"}
    if not clean_summary:
        return {"ok": False, "error": "summary is required"}
    try:
        tid = _resolve_team_id(api, team_id, kwargs)
        denied = _deny_if_team_not_in_channel_allowlist(api, tid, kwargs)
        if denied is not None:
            return denied
        store = _get_team_room_store(api)
        if store is None:
            return {"ok": False, "error": "team room store unavailable"}
        try:
            roster = _get_team_roster(api, tid)
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc) or "failed to load team roster",
                "team_id": tid,
                "to_role": clean_to_role,
                "ledger_updated": False,
                "delivered": [],
                "message_sent": False,
                "message_recorded": False,
            }
        if not roster:
            return {
                "ok": False,
                "error": "team roster is empty or unavailable",
                "team_id": tid,
                "to_role": clean_to_role,
                "ledger_updated": False,
                "delivered": [],
                "message_sent": False,
                "message_recorded": False,
            }
        sender_agent_id, sender_role = _resolve_caller_identity(roster, "", kwargs)
        active_ids = {
            str(m.get("agent_id") or "").strip()
            for m in _active_roster_members(roster)
            if str(m.get("agent_id") or "").strip()
        }
        has_injected_agent_id = bool(str(kwargs.get("_agent_id") or "").strip())
        if (
            sender_agent_id.lower() == "leader"
            and not has_injected_agent_id
            and sender_agent_id not in active_ids
        ):
            sender_agent_id = ""
            sender_role = "leader"
        target_members = _match_members_by_role(roster, clean_to_role)
        raw_target_ids = [
            str(m.get("agent_id") or "").strip()
            for m in target_members
            if str(m.get("agent_id") or "").strip()
        ]
        filtered_members = [
            m for m in target_members
            if str(m.get("agent_id") or "").strip()
            and (not sender_agent_id or str(m.get("agent_id") or "").strip() != sender_agent_id)
        ]
        target_ids = [str(m.get("agent_id") or "").strip() for m in filtered_members]
        target_roles = [str(m.get("role") or clean_to_role).strip() for m in filtered_members]

        # Validate target role and exclude self-handoff before mutating ledger or tasks.
        if raw_target_ids and not target_ids:
            available_roles = sorted({
                str(m.get("role") or "").strip()
                for m in _active_roster_members(roster)
                if str(m.get("role") or "").strip()
                and str(m.get("agent_id") or "").strip() != sender_agent_id
            })
            return {
                "ok": False,
                "error": f"self-handoff is not allowed (role: {clean_to_role})",
                "team_id": tid,
                "to_role": clean_to_role,
                "available_roles": available_roles,
                "ledger_updated": False,
                "delivered": [],
                "message_sent": False,
                "message_recorded": False,
            }
        if not target_ids:
            available_roles = sorted({
                str(m.get("role") or "").strip()
                for m in _active_roster_members(roster)
                if str(m.get("role") or "").strip()
            })
            return {
                "ok": False,
                "error": f"no matching active team member for role: {clean_to_role}",
                "team_id": tid,
                "to_role": clean_to_role,
                "available_roles": available_roles,
                "ledger_updated": False,
                "delivered": [],
                "message_sent": False,
                "message_recorded": False,
            }

        target_label = target_roles[0] if target_roles else clean_to_role

        # Validate task_status and task_id BEFORE delivering or mutating ledger/task.
        clean_task_id = str(task_id or "").strip()
        explicit_status = str(task_status or "").strip().lower()
        if explicit_status:
            from argusai.core.assistant.team_room import TEAM_TASK_STATUSES

            if explicit_status not in TEAM_TASK_STATUSES:
                return {
                    "ok": False,
                    "error": f"invalid task_status: {explicit_status}",
                    "team_id": tid,
                    "to_role": target_label,
                    "ledger_updated": False,
                    "delivered": [],
                    "message_sent": False,
                    "message_recorded": False,
                }
        if clean_task_id:
            try:
                list_fn = getattr(api, "list_team_tasks", None)
                if callable(list_fn):
                    res = list_fn(tid)
                    if isinstance(res, dict):
                        if res.get("ok") is False:
                            return {
                                "ok": False,
                                "error": str(res.get("error") or "failed to list team tasks"),
                                "team_id": tid,
                                "to_role": target_label,
                                "ledger_updated": False,
                                "delivered": [],
                                "message_sent": False,
                                "message_recorded": False,
                            }
                        existing_tasks = res.get("tasks") if isinstance(res.get("tasks"), list) else []
                    elif isinstance(res, list):
                        existing_tasks = res
                    else:
                        return {
                            "ok": False,
                            "error": "invalid team tasks response",
                            "team_id": tid,
                            "to_role": target_label,
                            "ledger_updated": False,
                            "delivered": [],
                            "message_sent": False,
                            "message_recorded": False,
                        }
                else:
                    existing_tasks = store.list_tasks(tid)
            except Exception as exc:
                return {
                    "ok": False,
                    "error": f"failed to validate task_id: {exc}",
                    "team_id": tid,
                    "to_role": target_label,
                    "ledger_updated": False,
                    "delivered": [],
                    "message_sent": False,
                    "message_recorded": False,
                }
            if not any(
                isinstance(t, dict) and str(t.get("id") or "").strip() == clean_task_id
                for t in existing_tasks
            ):
                return {
                    "ok": False,
                    "error": f"task not found: {clean_task_id}",
                    "team_id": tid,
                    "to_role": target_label,
                    "ledger_updated": False,
                    "delivered": [],
                    "message_sent": False,
                    "message_recorded": False,
                }

        # Pre-check hop limit for member callers BEFORE delivering or mutating ledger/task.
        if sender_agent_id:
            from argusai.core.assistant.team_room import TEAM_ROOM_MAX_HOPS

            hop_count = 0
            get_hop_fn = getattr(store, "get_member_hop_count", None)
            load_meta_fn = getattr(store, "load_meta", None)
            if callable(get_hop_fn):
                try:
                    hop_count = max(0, int(get_hop_fn(tid, sender_agent_id) or 0))
                except Exception as exc:
                    return {
                        "ok": False,
                        "error": f"failed to read member hop count: {exc}",
                        "error_code": "team_hop_check_failed",
                        "team_id": tid,
                        "to_role": target_label,
                        "ledger_updated": False,
                        "delivered": [],
                        "message_sent": False,
                        "message_recorded": False,
                    }
            elif callable(load_meta_fn):
                try:
                    meta = load_meta_fn(tid)
                    if not isinstance(meta, dict):
                        raise ValueError("invalid team metadata")
                    hops = meta.get("member_hop_counts")
                    if hops is not None and not isinstance(hops, dict):
                        raise ValueError("invalid member_hop_counts")
                    if isinstance(hops, dict):
                        hop_count = max(0, int(hops.get(sender_agent_id) or 0))
                except Exception as exc:
                    return {
                        "ok": False,
                        "error": f"failed to read team hop metadata: {exc}",
                        "error_code": "team_hop_check_failed",
                        "team_id": tid,
                        "to_role": target_label,
                        "ledger_updated": False,
                        "delivered": [],
                        "message_sent": False,
                        "message_recorded": False,
                    }
            if hop_count >= TEAM_ROOM_MAX_HOPS:
                return {
                    "ok": False,
                    "error": (
                        f"Team Room routing capped after {hop_count} hops (max {TEAM_ROOM_MAX_HOPS}); "
                        "send a leader message or call team_resume_routing to resume."
                    ),
                    "error_code": "team_loop_capped",
                    "loop_capped": True,
                    "room_hop_count": hop_count,
                    "team_id": tid,
                    "to_role": target_label,
                    "ledger_updated": False,
                    "delivered": [],
                    "message_sent": False,
                    "message_recorded": False,
                }

        findings_list = list(findings) if isinstance(findings, (list, tuple)) else []
        artifacts_list = list(artifacts) if isinstance(artifacts, (list, tuple)) else []
        evidence_list = list(evidence_refs) if isinstance(evidence_refs, (list, tuple)) else []

        from_label = f" from @{sender_role}" if sender_role else ""
        lines = [f"@{target_label} [Handoff{from_label}] {clean_summary}"]
        if clean_task_id:
            lines.append(f"Task: {clean_task_id}")
        if findings_list:
            lines.append(f"Findings recorded: {len(findings_list)}")
        if artifacts_list:
            lines.append(f"Artifacts recorded: {len(artifacts_list)}")
        if evidence_list:
            lines.append(f"Evidence refs recorded: {len(evidence_list)}")
        if findings_list or artifacts_list or evidence_list:
            lines.append("Call team_ledger_read for full deduplicated details.")
        handoff_text = "\n".join(lines)

        # Deliver BEFORE mutating ledger or task so atomic hop-limit checks inside
        # team_lock (or hard delivery failures) leave ledger and task untouched.
        delivered: list[str] = []
        deferred: list[Any] = []
        skipped: list[Any] = []
        delivery_errors: list[Any] = []
        message_sent = False
        message_recorded = False
        send_error = ""
        loop_capped = False
        error_code = ""
        deliver_fn = getattr(api, "deliver_team_handoff", None)
        send_fn = getattr(api, "send_team_message", None)
        try:
            if target_ids and callable(deliver_fn):
                send_res = deliver_fn(
                    tid,
                    from_agent_id=sender_agent_id,
                    from_role=sender_role,
                    to_agent_ids=target_ids,
                    message=handoff_text,
                    visibility="group",
                )
                if isinstance(send_res, dict):
                    delivered = [str(aid) for aid in (send_res.get("delivered") or []) if str(aid)]
                    raw_deferred = send_res.get("deferred")
                    if isinstance(raw_deferred, (list, tuple)) and raw_deferred:
                        deferred = list(raw_deferred)
                    raw_skipped = send_res.get("skipped")
                    if isinstance(raw_skipped, (list, tuple)) and raw_skipped:
                        skipped = list(raw_skipped)
                    raw_errors = send_res.get("errors")
                    if isinstance(raw_errors, (list, tuple)) and raw_errors:
                        delivery_errors = list(raw_errors)
                    error_code = str(send_res.get("error_code") or "")
                    loop_capped = bool(send_res.get("loop_capped")) or error_code == "team_loop_capped"
                    message_sent = bool(send_res.get("ok")) and error_code != "team_loop_capped"
                    message_recorded = message_sent or bool(send_res.get("message"))
                    if not message_sent:
                        send_error = str(send_res.get("error") or "targeted handoff delivery failed")
                else:
                    send_error = "targeted handoff delivery failed"
            elif sender_agent_id:
                # Fail closed for member callers when atomic deliver_team_handoff is unavailable
                # so hop limits and routing guards cannot be bypassed via unguarded append_message.
                error_code = "team_delivery_unavailable"
                send_error = "deliver_team_handoff unavailable for member handoff"
            elif target_ids and callable(send_fn):
                # External operator fallback only: never spoof leader identity for members.
                send_res = send_fn(tid, handoff_text, target_ids, "group")
                if isinstance(send_res, dict):
                    delivered = [str(aid) for aid in (send_res.get("delivered") or []) if str(aid)]
                    raw_deferred = send_res.get("deferred")
                    if isinstance(raw_deferred, (list, tuple)) and raw_deferred:
                        deferred = list(raw_deferred)
                    raw_skipped = send_res.get("skipped")
                    if isinstance(raw_skipped, (list, tuple)) and raw_skipped:
                        skipped = list(raw_skipped)
                    raw_errors = send_res.get("errors")
                    if isinstance(raw_errors, (list, tuple)) and raw_errors:
                        delivery_errors = list(raw_errors)
                    message_sent = bool(send_res.get("ok"))
                    message_recorded = message_sent or bool(send_res.get("message"))
                    if not message_sent:
                        send_error = str(send_res.get("error") or "targeted handoff delivery failed")
                else:
                    send_error = "targeted handoff delivery failed"
            else:
                store.append_message(
                    tid,
                    content=handoff_text,
                    target_agent_ids=target_ids,
                    target_roles=target_roles or [clean_to_role],
                    role="assistant" if sender_agent_id else "user",
                    sender="member" if sender_agent_id else "leader",
                    sender_agent_id=sender_agent_id,
                    sender_role=sender_role,
                    visibility="group",
                )
                message_recorded = True
                _notify_team_changed(api, tid, event_kind="room_message")
        except Exception as exc:
            send_error = str(exc) or "targeted handoff delivery failed"

        if send_error:
            out_fail: dict[str, Any] = {
                "ok": False,
                "team_id": tid,
                "to_role": target_label,
                "target_agent_ids": target_ids,
                "delivered": delivered,
                "message_sent": message_sent,
                "message_recorded": message_recorded,
                "ledger_updated": False,
                "error": send_error,
                "note": (
                    f"Targeted handoff delivery failed ({send_error}); "
                    "ledger and task were not updated. Do not repeat @mention in your final reply."
                ),
            }
            if loop_capped:
                out_fail["loop_capped"] = True
            if error_code:
                out_fail["error_code"] = error_code
            if deferred:
                out_fail["deferred"] = deferred
            if skipped:
                out_fail["skipped"] = skipped
            if delivery_errors:
                out_fail["errors"] = delivery_errors
            return out_fail

        ledger_role = sender_role if sender_agent_id else (sender_role or "leader")
        ledger = store.append_ledger(
            tid,
            agent_id=sender_agent_id,
            role_name=ledger_role,
            findings=findings_list,
            artifacts=artifacts_list,
            evidence_refs=evidence_list,
        )
        ledger_counts = {
            "findings": len(ledger.get("findings") or []),
            "artifacts": len(ledger.get("artifacts") or []),
            "evidence_refs": len(ledger.get("evidence_refs") or []),
        }
        if findings_list or artifacts_list or evidence_list:
            _notify_team_changed(api, tid, event_kind="updated")

        updated_task: dict[str, Any] | None = None
        task_error = ""
        if clean_task_id:
            task_patch: dict[str, Any] = {"result_summary": clean_summary}
            if explicit_status:
                task_patch["status"] = explicit_status
            try:
                upsert_fn = getattr(api, "upsert_team_task", None)
                if callable(upsert_fn):
                    res = upsert_fn(tid, {"id": clean_task_id, **task_patch})
                    if isinstance(res, dict) and res.get("ok") is False:
                        task_error = str(res.get("error") or "task update failed")
                    elif isinstance(res, dict):
                        updated_task = res.get("task") if isinstance(res.get("task"), dict) else res
                else:
                    updated_task = store.update_task(tid, clean_task_id, task_patch)
                    _notify_team_changed(api, tid, event_kind="updated")
            except (FileNotFoundError, KeyError, ValueError, OSError) as exc:
                task_error = str(exc)

        ok = not task_error
        partial_parts: list[str] = []
        if delivery_errors:
            partial_parts.append(f"{len(delivery_errors)} error(s)")
        if deferred:
            partial_parts.append(f"{len(deferred)} deferred")
        if task_error:
            if partial_parts:
                note = (
                    f"Targeted handoff partially routed ({', '.join(partial_parts)}), "
                    f"and task update failed ({task_error})."
                )
            else:
                note = f"Targeted handoff routed, but task update failed ({task_error})."
        elif partial_parts:
            note = (
                f"Targeted handoff recorded in ledger and partially routed ({', '.join(partial_parts)}); "
                "do not repeat @mention in your final reply."
            )
        else:
            note = (
                "Targeted handoff recorded in ledger and routed only to the matching role; "
                "do not repeat @mention in your final reply."
            )

        out: dict[str, Any] = {
            "ok": ok,
            "team_id": tid,
            "to_role": target_label,
            "target_agent_ids": target_ids,
            "delivered": delivered,
            "message_sent": message_sent,
            "message_recorded": message_recorded,
            "ledger_updated": True,
            "ledger_counts": ledger_counts,
            "note": note,
        }
        if deferred:
            out["deferred"] = deferred
        if skipped:
            out["skipped"] = skipped
        if delivery_errors:
            out["errors"] = delivery_errors
        if updated_task is not None:
            out["task"] = updated_task
        if task_error:
            out["task_error"] = task_error
        return out
    except (FileNotFoundError, ValueError, OSError, RuntimeError) as exc:
        return {"ok": False, "error": str(exc)}


def team_ledger_read(api: Any, team_id: str = "", **kwargs: Any) -> dict[str, Any]:
    """Read deduplicated findings, artifacts, and evidence_refs from a standing team's ledger."""
    try:
        tid = _resolve_team_id(api, team_id, kwargs)
        denied = _deny_if_team_not_in_channel_allowlist(api, tid, kwargs)
        if denied is not None:
            return denied
        ledger_fn = getattr(api, "get_team_ledger", None)
        if callable(ledger_fn):
            res = ledger_fn(tid)
            if isinstance(res, dict):
                if res.get("ok") is False:
                    return res
                inner = res.get("ledger") if isinstance(res.get("ledger"), dict) else res
                return {
                    "ok": True,
                    "team_id": str(res.get("team_id") or tid),
                    "findings": list(inner.get("findings") or []),
                    "artifacts": list(inner.get("artifacts") or []),
                    "evidence_refs": list(inner.get("evidence_refs") or []),
                }
        store = _get_team_room_store(api)
        if store is None:
            return {"ok": False, "error": "team room store unavailable"}
        ledger = store.get_ledger(tid)
        return {
            "ok": True,
            "team_id": tid,
            "findings": list(ledger.get("findings") or []),
            "artifacts": list(ledger.get("artifacts") or []),
            "evidence_refs": list(ledger.get("evidence_refs") or []),
        }
    except (FileNotFoundError, ValueError, OSError) as exc:
        return {"ok": False, "error": str(exc)}


def get_settings(api: Any, **kwargs: Any) -> dict[str, Any]:
    return api.get_settings()


# === Action executors ===

def create_scan(api: Any, url: str = "", name: str = "", scope: str | list[str] = "",
                paths: str = "", checks: list[str] | None = None,
                cdp_url: str = "", **kwargs: Any) -> dict[str, Any]:
    """Create a scan task. AI-initiated scans always run headless; the
    "observe browser" / visualization options are intentionally not exposed
    to the model and can only be enabled via the New Scan form in the UI.
    """
    if not url:
        return {"error": "url is required"}
    check_list = list(checks or [])
    params: dict[str, Any] = {
        "url": url.strip(),
        "name": name.strip() if name else "",
        "headless": True,
    }
    if scope:
        params["scope"] = [s.strip() for s in scope.split(",") if s.strip()] if isinstance(scope, str) else list(scope)
    if paths:
        params["paths"] = [p.strip() for p in paths.split("\n") if p.strip()]
    if check_list:
        params["checks"] = check_list
    if cdp_url:
        params["cdp_url"] = cdp_url.strip()
    return api.create_task(params)


def cancel_task(api: Any, task_id: str = "", **kwargs: Any) -> dict[str, Any]:
    return api.cancel_task(task_id)


def delete_task(api: Any, task_id: str = "", **kwargs: Any) -> dict[str, Any]:
    return api.delete_task(task_id)


def rescan_task(api: Any, task_id: str = "", **kwargs: Any) -> dict[str, Any]:
    return api.rescan_task(task_id)


def start_proxy(
    api: Any,
    host: str = "127.0.0.1",
    port: int = 8866,
    scope: str = "",
    deny_hosts: str = "",
    intercept_mode: str = "all",
    mime_allow: str = "",
    use_system_proxy: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "host": host,
        "port": port,
        "use_system_proxy": bool(use_system_proxy),
        "intercept_mode": (intercept_mode or "all").strip().lower(),
    }
    if scope:
        params["scope"] = [s.strip() for s in scope.split(",") if s.strip()]
    if deny_hosts:
        params["deny_hosts"] = [s.strip() for s in deny_hosts.split(",") if s.strip()]
    if mime_allow:
        params["mime_allow"] = [s.strip() for s in mime_allow.split(",") if s.strip()]
    return api.start_proxy(params)


def stop_proxy(api: Any, **kwargs: Any) -> dict[str, Any]:
    return api.stop_proxy()


def update_settings(api: Any, ai_enabled: bool | None = None, proxy_host: str | None = None,
                    proxy_port: int | None = None, proxy_scope: str | None = None,
                    proxy_deny_hosts: str | None = None, proxy_intercept_mode: str | None = None,
                    proxy_mime_allow: str | None = None,
                    **kwargs: Any) -> dict[str, Any]:
    current = api.get_settings()
    ai = current.get("ai", {})
    proxy = current.get("proxy", {})
    if ai_enabled is not None:
        ai["enabled"] = ai_enabled
    if proxy_host is not None:
        proxy["host"] = proxy_host
    if proxy_port is not None:
        proxy["port"] = proxy_port
    if proxy_scope is not None:
        proxy["scope"] = [s.strip() for s in proxy_scope.split(",") if s.strip()]
    if proxy_deny_hosts is not None:
        proxy["deny_hosts"] = [s.strip() for s in proxy_deny_hosts.split(",") if s.strip()]
    if proxy_intercept_mode is not None:
        proxy["intercept_mode"] = (proxy_intercept_mode or "all").strip().lower()
    if proxy_mime_allow is not None:
        proxy["mime_allow"] = [s.strip() for s in proxy_mime_allow.split(",") if s.strip()]
    return api.save_settings({"ai": ai, "proxy": proxy})


def test_ai_connection(api: Any, **kwargs: Any) -> dict[str, Any]:
    settings = api.get_settings()
    endpoints = [ep for ep in settings.get("ai", {}).get("endpoints", []) if ep.get("enabled", True)]
    if not endpoints:
        return {"error": "No enabled AI endpoints configured."}
    results = []
    for ep in endpoints:
        result = api.test_ai_endpoint(ep)
        results.append({"name": ep.get("name", ""), "ok": result.get("ok", False), "error": result.get("error", "")})
    return {"results": results, "all_ok": all(r["ok"] for r in results)}


def launch_chrome(api: Any, port: int = 9222, **kwargs: Any) -> dict[str, Any]:
    return api.launch_chrome({"port": port})


# === Temporary probes and network tools ===


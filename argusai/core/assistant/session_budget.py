"""AssistantSession method mixin split from session.py."""

from __future__ import annotations

import hashlib
import inspect
import itertools
import json
import logging
import re
import time
from typing import Any, Iterable, Sequence

from .attachments import *
from .messages import *
from .output import *
from .skills import *
from .streaming import *
from .tools import *
from .ui_protocol import selection_reference_to_prompt_text

log = logging.getLogger("argusai.assistant")


def _utf8_size(value: Any) -> int:
    if value is None or value == "":
        return 0
    if isinstance(value, bytes):
        return len(value)
    if isinstance(value, str):
        return len(value.encode("utf-8", errors="ignore"))
    try:
        return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8", errors="ignore"))
    except Exception:
        return len(str(value).encode("utf-8", errors="ignore"))


def _message_visible_bytes(message: Any) -> int:
    if isinstance(message, dict):
        content = message.get("content")
        tool_calls = message.get("tool_calls")
        reasoning = message.get("reasoning_content")
        prompt_ctx = message.get("prompt_context")
    else:
        content = getattr(message, "content", None)
        tool_calls = getattr(message, "tool_calls", None)
        reasoning = getattr(message, "reasoning_content", None)
        prompt_ctx = getattr(message, "prompt_context", None)
    return _utf8_size(content) + _utf8_size(prompt_ctx) + _utf8_size(reasoning) + _utf8_size(tool_calls)


def estimate_visible_context_bytes(
    history: Any,
    *,
    memory_summary: str = "",
    system_catalog: str = "",
) -> int:
    total = _utf8_size(memory_summary) + _utf8_size(system_catalog)
    if not history:
        return total
    for message in history:
        total += _message_visible_bytes(message)
    return total


def _usage_input_tokens(usage: Any) -> tuple[int, int]:
    if not isinstance(usage, dict):
        return 0, 0
    try:
        last_input = max(0, int(usage.get("input_tokens") or 0))
    except (TypeError, ValueError):
        last_input = 0
    try:
        last_output = max(0, int(usage.get("output_tokens") or 0))
    except (TypeError, ValueError):
        last_output = 0
    return last_input, last_output


def combine_context_size(
    *,
    history_bytes: int,
    last_prompt_bytes: int = 0,
    last_prompt_history_bytes: int = 0,
    last_input_tokens: int = 0,
    last_output_tokens: int = 0,
) -> tuple[int, int]:
    """Prefer the provider's last ``prompt_tokens``; only estimate the delta.

    ``bytes // 4`` is a trend heuristic, not a tokenizer. Using it for the
    whole window inflates the ring (UTF-8 JSON / CJK) far above billed
    tokens. Cursor-style fill is: last billed prompt + tokens added after
    that call (the reply and later tool results).
    """
    history_bytes = max(0, int(history_bytes or 0))
    last_prompt_bytes = max(0, int(last_prompt_bytes or 0))
    last_hist = max(0, int(last_prompt_history_bytes or 0))
    last_input = max(0, int(last_input_tokens or 0))
    last_output = max(0, int(last_output_tokens or 0))
    if last_input > 0:
        if last_hist:
            grown = max(0, (history_bytes - last_hist) // 4)
        else:
            grown = last_output
        used = last_input + grown
        return used, max(history_bytes, used * 4)
    if last_prompt_bytes and last_hist:
        used_bytes = history_bytes + max(0, last_prompt_bytes - last_hist)
    else:
        used_bytes = max(history_bytes, last_prompt_bytes)
    return max(0, used_bytes // 4), max(0, used_bytes)


def estimate_context_size_from_mapping(payload: dict[str, Any] | None) -> tuple[int, int]:
    data = payload if isinstance(payload, dict) else {}
    history_bytes = estimate_visible_context_bytes(
        data.get("history"),
        memory_summary=str(data.get("memory_summary") or ""),
        system_catalog=str(data.get("prompt_system_catalog") or ""),
    )
    try:
        last_bytes = max(0, int(data.get("last_prompt_bytes") or 0))
    except (TypeError, ValueError):
        last_bytes = 0
    try:
        last_history = max(0, int(data.get("last_prompt_history_bytes") or 0))
    except (TypeError, ValueError):
        last_history = 0
    last_input, last_output = _usage_input_tokens(data.get("last_token_usage"))
    return combine_context_size(
        history_bytes=history_bytes,
        last_prompt_bytes=last_bytes,
        last_prompt_history_bytes=last_history,
        last_input_tokens=last_input,
        last_output_tokens=last_output,
    )


_IMAGE_ESTIMATE_BYTES = 6400  # ~1600 tokens * 4 bytes/token
# Unified watermark compaction levels (as fractions of the model's context
# window).  ``R`` comes from ``assistant.auto_compact_ratio`` (default 0.60; 0
# disables proactive compaction).  When estimated prompt size exceeds ``R``,
# one compaction event advances the persisted watermark down toward low-water
# target ``T = R * _COMPACT_TARGET_FACTOR`` (0.36 at default R = 0.60).  The
# emergency hard ceiling ``_prompt_budget_bytes`` sits at
# ``max(0.70, min(0.95, R + 0.10))``, bounded above by
# ``context_window - endpoint_max_output_tokens`` when endpoint limits match.
_DEFAULT_COMPACT_RATIO = 0.60
_COMPACT_TARGET_FACTOR = 0.60
_COMPACT_RECENT_TURNS_PROTECTED_ROUNDS = 2
_INTERNAL_MESSAGE_KEYS = frozenset({"_in_turn", "_turn_uid", "_asst_uid", "_prompt_ctx_chars"})
_ELIDED_TOOL_RESULT_NOTE = (
    "result cleared from context to save space; "
    "re-run the tool or use artifact_read if you need it"
)
_COMPACT_ELIDE_EXCLUDE_TOOLS = frozenset({"target_map_get"})


def _stable_text_fp(text: Any) -> str:
    raw = str(text or "").encode("utf-8", errors="ignore")
    return hashlib.sha1(raw).hexdigest()[:12]


def _visual_attachment_note_for_item(att: dict[str, Any]) -> str:
    name = str(att.get("name") or "screenshot.png")
    path_val = str(
        att.get("path")
        or att.get("relative_path")
        or att.get("sandbox_path")
        or att.get("host_path")
        or ""
    ).strip()
    path_part = f"file: {path_val}; " if path_val else ""
    return (
        f"[screenshot {name} removed from context; {path_part}"
        "use vision_inspect_image to re-inspect]"
    )


def _has_visual_image_attachments(msg: dict[str, Any]) -> bool:
    atts = msg.get("attachments")
    if not isinstance(atts, list) or not atts:
        return False
    return any(
        isinstance(att, dict)
        and str(att.get("type") or "image").lower() == "image"
        and bool(att.get("data_base64") or att.get("data"))
        for att in atts
    )


def _visual_message_fp(msg: dict[str, Any]) -> str:
    parts: list[str] = []
    for att in msg.get("attachments") or ():
        if not isinstance(att, dict):
            continue
        if str(att.get("type") or "image").lower() != "image":
            continue
        b64 = str(att.get("data_base64") or att.get("data") or "")
        if not b64:
            continue
        path_val = str(
            att.get("path")
            or att.get("relative_path")
            or att.get("sandbox_path")
            or att.get("host_path")
            or ""
        ).strip()
        parts.append(
            f"{att.get('id') or ''}|{att.get('name') or ''}|{path_val}|"
            f"{len(b64)}|{_stable_text_fp(b64[:512])}"
        )
    return _stable_text_fp("\n".join(parts))


def _message_first_tool_id(msg: dict[str, Any]) -> str:
    for tc in msg.get("tool_calls") or ():
        if isinstance(tc, dict):
            tid = str(tc.get("id") or "").strip()
            if tid:
                return tid
    for blk in msg.get("provider_content") or ():
        if isinstance(blk, dict) and blk.get("type") == "tool_use":
            tid = str(blk.get("id") or "").strip()
            if tid:
                return tid
    return ""


def _strip_digest_block(text: Any, begin_marker: str, end_marker: str) -> str:
    if not isinstance(text, str):
        return ""
    if not text.startswith(begin_marker):
        return text
    end_idx = text.find(end_marker)
    if end_idx < 0:
        return text
    after = text[end_idx + len(end_marker) :]
    return after.lstrip("\r\n")


def _strip_internal_message_keys(msg: dict[str, Any]) -> dict[str, Any]:
    if not any(k in msg for k in _INTERNAL_MESSAGE_KEYS):
        return msg
    return {k: v for k, v in msg.items() if k not in _INTERNAL_MESSAGE_KEYS}


def _dedupe_preserve_order(items: Iterable[str], *, limit: int = 0) -> list[str]:
    seen: dict[str, None] = {}
    for raw in items:
        s = str(raw or "").strip()
        if s:
            seen[s] = None
    out = list(seen)
    if limit > 0 and len(out) > limit:
        return out[-limit:]
    return out


def _estimate_media_attachment_bytes(att: dict[str, Any]) -> int:
    """Fixed/dimension-based prompt budget cost for a media attachment."""
    if not isinstance(att, dict):
        return 0
    if not (att.get("data_base64") or att.get("data")):
        return 0
    kind = str(att.get("type") or "image").lower()
    if kind == "image":
        try:
            w = int(att.get("width") or 0)
            h = int(att.get("height") or 0)
        except (TypeError, ValueError):
            w = h = 0
        if w > 0 and h > 0:
            tokens = max(85, min(2048, int((w * h) / 750.0)))
            return tokens * 4
    return _IMAGE_ESTIMATE_BYTES


def _tool_name_by_call_id(messages: list[dict[str, Any]]) -> dict[str, str]:
    """Map tool_call_id -> unwrapped tool name from preceding assistant messages."""
    mapping: dict[str, str] = {}
    for m in messages:
        if m.get("role") != "assistant":
            continue
        for tc in m.get("tool_calls") or ():
            if not isinstance(tc, dict):
                continue
            tid = str(tc.get("id") or "").strip()
            if not tid:
                continue
            fn_name = str((tc.get("function") or {}).get("name") or "").strip()
            if fn_name and fn_name != INVOKE_CATALOGUE_TOOL:
                mapping[tid] = fn_name
                continue
            inner, _ = resolve_session_tool_call(tc)
            if inner:
                mapping[tid] = inner
        for blk in m.get("provider_content") or ():
            if not isinstance(blk, dict) or blk.get("type") != "tool_use":
                continue
            tid = str(blk.get("id") or "").strip()
            bname = str(blk.get("name") or "").strip()
            binput = blk.get("input") if isinstance(blk.get("input"), dict) else {}
            inner, _ = unwrap_catalogue_invoke(bname, binput)
            if tid and inner:
                mapping[tid] = inner
    return mapping


def _message_prompt_size_bytes(message: dict[str, Any]) -> int:
    """Estimate message wire bytes, replacing raw base64 media payloads with token estimates."""
    extra_media_bytes = 0
    sanitized: dict[str, Any] | None = None
    if any(k in message for k in _INTERNAL_MESSAGE_KEYS):
        sanitized = {k: v for k, v in message.items() if k not in _INTERNAL_MESSAGE_KEYS}
    attachments = message.get("attachments")
    if isinstance(attachments, list) and attachments:
        stripped_atts: list[Any] = []
        changed = False
        for att in attachments:
            if isinstance(att, dict) and (att.get("data_base64") or att.get("data")):
                extra_media_bytes += _estimate_media_attachment_bytes(att)
                stripped_atts.append({
                    k: v for k, v in att.items() if k not in {"data_base64", "data"}
                })
                changed = True
            else:
                stripped_atts.append(att)
        if changed:
            sanitized = {**(sanitized or message), "attachments": stripped_atts}
    content = (sanitized or message).get("content")
    if isinstance(content, list):
        new_blocks: list[Any] = []
        content_changed = False
        for blk in content:
            if (
                isinstance(blk, dict)
                and blk.get("type") == "image_url"
                and isinstance(blk.get("image_url"), dict)
                and str(blk["image_url"].get("url") or "").startswith("data:")
            ):
                extra_media_bytes += _IMAGE_ESTIMATE_BYTES
                new_blocks.append({"type": "image_url", "image_url": {"url": "data:<omitted>"}})
                content_changed = True
            else:
                new_blocks.append(blk)
        if content_changed:
            sanitized = {**(sanitized or message), "content": new_blocks}
    target = sanitized if sanitized is not None else message
    try:
        base = len(json.dumps(target, ensure_ascii=False, default=str).encode("utf-8", errors="ignore"))
    except Exception:
        c = target.get("content")
        base = len(c.encode("utf-8", errors="ignore")) if isinstance(c, str) else 0
    return base + extra_media_bytes


def _encoded_content_bytes(content: str) -> int:
    """Cost of the string inside the request JSON, excluding its two quotes."""
    return _utf8_size(json.dumps(content, ensure_ascii=False)) - 2


def _latest_batch_start(messages: list[dict[str, Any]], indices: list[int]) -> int:
    """Keep all siblings of the last result together, even beyond keep_last."""
    if not indices:
        return len(messages)
    start = indices[-1]
    while start and messages[start - 1].get("role") == "tool":
        start -= 1
    if start and messages[start - 1].get("role") == "assistant":
        return start
    # No calling assistant in a partial transcript. Protect the last result.
    return indices[-1]


class SessionBudgetMixin:
    def _tool_result_hint(self, content: str, *, flag: str) -> dict[str, Any]:
        """Bound metadata by dropping fields, never by slicing encoded JSON."""
        hint: dict[str, Any] = {flag: True, "_orig_bytes": _utf8_size(content)}
        if flag == "_elided":
            hint["_note"] = _ELIDED_TOOL_RESULT_NOTE
        try:
            obj = json.loads(content)
        except Exception:
            return hint
        if isinstance(obj, dict):
            cap = self._tool_result_summary_cap()
            for k in (
                "ok", "error_code", "stopped", "delivered_to_user",
                "auto_continued", "agent_must_choose", "skipped", "reason",
                "error", "case_id", "artifact_ref", "evidence_ref", "interaction_ref",
                "status", "count", "total", "id", "name", "url", "target_url",
                "kind", "artifact_refs", "artifact_title", "interaction_refs", "finding_uid",
                "job_id", "oracle_id", "task_id",
            ):
                if k in obj:
                    v = obj[k]
                    if isinstance(v, str) and len(v) > 80:
                        v = v[:80] + "..."
                    hint[k] = v
                    if cap > 0 and len(json.dumps(hint, ensure_ascii=False)) > cap:
                        del hint[k]
        return hint

    def _elide_tool_results(
        self, messages: list[dict[str, Any]], indices: Iterable[int], *, needed: int | None = None,
    ) -> int:
        """Replace only older results, oldest first, without mutating shared dicts."""
        saved = 0
        for i in indices:
            if needed is not None and saved >= needed:
                break
            content = messages[i].get("content")
            if not isinstance(content, str) or content.startswith('{"_elided"'):
                continue
            hint = self._tool_result_hint(content, flag="_elided")
            summary = json.dumps(hint, ensure_ascii=False)
            delta = _encoded_content_bytes(content) - _encoded_content_bytes(summary)
            if delta > 0:
                messages[i] = {**messages[i], "content": summary}
                saved += delta
        return saved

    # -- Unified watermark compaction state --------------------------------

    @staticmethod
    def _empty_compaction_state() -> dict[str, Any]:
        return {
            "elided_tool_call_ids": [],
            "stripped_reasoning_keys": [],
            "evicted_visual_keys": [],
            "dropped_turn_keys": [],
            "frozen_digest": "",
            "digest_goals": [],
            "digest_conclusions": [],
            "digest_refs": [],
            "digest_endpoints": [],
            "digest_findings": [],
            "digest_files": [],
            "llm_checkpoint": "",
            "watermark_generation": 0,
        }

    def _get_compaction_state(self) -> dict[str, Any]:
        state = getattr(self, "_compaction_state", None)
        if not isinstance(state, dict):
            state = self._empty_compaction_state()
            self._compaction_state = state
        else:
            for key, default in self._empty_compaction_state().items():
                if key not in state or (isinstance(default, list) and not isinstance(state[key], list)):
                    state[key] = list(default) if isinstance(default, list) else default
            for skey in ("frozen_digest", "llm_checkpoint"):
                if not isinstance(state.get(skey), str):
                    state[skey] = str(state.get(skey) or "")
            try:
                state["watermark_generation"] = max(0, int(state.get("watermark_generation") or 0))
            except (TypeError, ValueError):
                state["watermark_generation"] = 0
        # Keep any manually injected legacy ``_elided_tool_call_ids`` in sync.
        legacy_set = getattr(self, "_elided_tool_call_ids", None)
        if isinstance(legacy_set, set) and legacy_set:
            existing = set(state["elided_tool_call_ids"])
            missing = [tid for tid in sorted(legacy_set) if tid and tid not in existing]
            if missing:
                state["elided_tool_call_ids"].extend(missing)
        return state

    def _sync_elided_ids_from_state(self) -> None:
        state = getattr(self, "_compaction_state", None)
        if not isinstance(state, dict):
            self._elided_tool_call_ids = set()
            return
        self._elided_tool_call_ids = {
            str(x).strip() for x in state.get("elided_tool_call_ids") or () if str(x).strip()
        }

    def _reset_compaction_state(self) -> None:
        self._compaction_state = self._empty_compaction_state()
        self._elided_tool_call_ids = set()

    def _serialize_compaction_state(self) -> dict[str, Any]:
        state = self._get_compaction_state()
        out: dict[str, Any] = {}
        for key in (
            "elided_tool_call_ids",
            "stripped_reasoning_keys",
            "evicted_visual_keys",
            "dropped_turn_keys",
        ):
            vals = _dedupe_preserve_order(state.get(key) or (), limit=4000)
            if vals:
                out[key] = vals
        frozen = str(state.get("frozen_digest") or "")
        if frozen:
            out["frozen_digest"] = frozen
        llm_ckpt = str(state.get("llm_checkpoint") or "").strip()
        if llm_ckpt:
            out["llm_checkpoint"] = llm_ckpt[:1600]
        gen = int(state.get("watermark_generation") or 0)
        if gen > 0:
            out["watermark_generation"] = gen
        for key, cap in (
            ("digest_goals", 100),
            ("digest_conclusions", 40),
            ("digest_refs", 100),
            ("digest_endpoints", 40),
            ("digest_findings", 40),
            ("digest_files", 40),
        ):
            vals = [str(x) for x in (state.get(key) or ()) if str(x or "").strip()]
            if vals:
                out[key] = vals[-cap:]
        return out

    def _load_compaction_state(
        self,
        raw: Any,
        *,
        legacy_elided_ids: Any = None,
    ) -> None:
        state = self._empty_compaction_state()
        if isinstance(raw, dict):
            for key in (
                "elided_tool_call_ids",
                "stripped_reasoning_keys",
                "evicted_visual_keys",
                "dropped_turn_keys",
            ):
                if isinstance(raw.get(key), list):
                    state[key] = _dedupe_preserve_order(raw[key], limit=4000)
            if isinstance(raw.get("frozen_digest"), str):
                state["frozen_digest"] = raw["frozen_digest"]
            if isinstance(raw.get("llm_checkpoint"), str):
                state["llm_checkpoint"] = raw["llm_checkpoint"][:1600]
            try:
                state["watermark_generation"] = max(0, int(raw.get("watermark_generation") or 0))
            except (TypeError, ValueError):
                state["watermark_generation"] = 0
            for key, cap in (
                ("digest_goals", 100),
                ("digest_conclusions", 40),
                ("digest_refs", 100),
                ("digest_endpoints", 40),
                ("digest_findings", 40),
                ("digest_files", 40),
            ):
                if isinstance(raw.get(key), list):
                    state[key] = [str(x) for x in raw[key] if str(x or "").strip()][-cap:]
        if isinstance(legacy_elided_ids, list):
            merged = [*state["elided_tool_call_ids"], *(str(x).strip() for x in legacy_elided_ids)]
            state["elided_tool_call_ids"] = _dedupe_preserve_order(merged, limit=4000)
        self._compaction_state = state
        self._sync_elided_ids_from_state()

    @staticmethod
    def _is_replayed_visual_history_msg(h: Any) -> bool:
        if getattr(h, "role", "") != "user" or not getattr(h, "hidden", False):
            return False
        if not getattr(h, "attachments", None):
            return False
        src = str(getattr(h, "source", "") or "").strip().lower()
        if src == "visual_tool":
            return True
        return str(getattr(h, "content", "") or "").startswith("Visual attachment(s) captured")

    @staticmethod
    def _render_history_message_content(h: Any) -> str:
        content = getattr(h, "content", "") or ""
        if getattr(h, "role", "") == "user" and getattr(h, "selection_reference", None):
            ref_text = selection_reference_to_prompt_text(h.selection_reference)
            if ref_text:
                content = (content.rstrip() + "\n\n" + ref_text).strip()
        return content

    @staticmethod
    def _next_turn_uid(content: str, counts: dict[str, int]) -> str:
        fp = _stable_text_fp(content)
        occ = counts.get(fp, 0)
        counts[fp] = occ + 1
        return f"turn:{fp}:{occ}"

    @staticmethod
    def _next_asst_uid(content: str, reasoning_content: str, counts: dict[str, int]) -> str:
        fp = _stable_text_fp(f"{content or ''}\0{reasoning_content or ''}")
        occ = counts.get(fp, 0)
        counts[fp] = occ + 1
        return f"asst:{fp}:{occ}"

    def _history_prefix_uid_counts(
        self,
        prefix_len: int,
    ) -> tuple[dict[str, int], dict[str, int], str]:
        user_counts: dict[str, int] = {}
        asst_counts: dict[str, int] = {}
        last_turn_uid = ""
        history = getattr(self, "history", None) or ()
        limit = max(0, int(prefix_len))
        for h in history[:limit]:
            if getattr(h, "hidden", False) or getattr(h, "source", "") == "cron_result":
                continue
            role = getattr(h, "role", "")
            if role == "user":
                last_turn_uid = self._next_turn_uid(
                    self._render_history_message_content(h), user_counts,
                )
            elif (
                role == "assistant"
                and getattr(h, "reasoning_content", "")
                and not getattr(h, "tool_calls", None)
                and not getattr(h, "provider_content", None)
            ):
                self._next_asst_uid(
                    getattr(h, "content", "") or "",
                    getattr(h, "reasoning_content", "") or "",
                    asst_counts,
                )
        return user_counts, asst_counts, last_turn_uid

    def _enforce_history_safety_cap_in_place(self) -> int:
        """Fold oldest whole turns in one jump only if surviving history exceeds the 5,000-msg safety cap."""
        history = getattr(self, "history", None) or []
        cap = int(getattr(self, "_HISTORY_SAFETY_CAP", 5000) or 5000)
        if len(history) <= cap:
            return 0
        low_water = min(cap, max(1, int(getattr(self, "_HISTORY_SAFETY_LOW_WATER", 3000) or 3000)))
        state = self._get_compaction_state()
        dropped_tkeys = {str(x) for x in (state.get("dropped_turn_keys") or ()) if str(x)}

        # Group real turns across self.history; never fold the last real user turn.
        user_counts: dict[str, int] = {}
        turn_spans: list[tuple[str, int, int, int]] = []  # (tkey, start_idx, end_idx, visible_count)
        cur_key = ""
        cur_start = -1
        cur_vis = 0
        for idx, h in enumerate(history):
            if getattr(h, "hidden", False) or getattr(h, "source", "") == "cron_result":
                continue
            if getattr(h, "role", "") == "user":
                if cur_key and cur_start >= 0:
                    turn_spans.append((cur_key, cur_start, idx, cur_vis))
                cur_key = self._next_turn_uid(self._render_history_message_content(h), user_counts)
                cur_start = idx
                cur_vis = 1
            elif cur_key:
                cur_vis += 1
        if cur_key and cur_start >= 0:
            turn_spans.append((cur_key, cur_start, len(history), cur_vis))

        if len(turn_spans) <= 1:
            return 0
        surviving_spans = [
            span for span in turn_spans[:-1] if span[0] not in dropped_tkeys
        ]
        active_count = turn_spans[-1][3]
        surviving_count = active_count + sum(span[3] for span in surviving_spans)
        if surviving_count <= cap:
            return 0

        goals = list(state.get("digest_goals") or ())
        conclusions = list(state.get("digest_conclusions") or ())
        refs: dict[str, None] = dict.fromkeys(str(r) for r in (state.get("digest_refs") or ()))
        endpoints: dict[str, None] = dict.fromkeys(str(x) for x in (state.get("digest_endpoints") or ()))
        findings: dict[str, None] = dict.fromkeys(str(x) for x in (state.get("digest_findings") or ()))
        files: dict[str, None] = dict.fromkeys(str(x) for x in (state.get("digest_files") or ()))
        folded = 0
        for tkey, s_idx, e_idx, vis_count in surviving_spans:
            if surviving_count <= low_water:
                break
            chunk_msgs: list[dict[str, Any]] = []
            for h in history[s_idx:e_idx]:
                if getattr(h, "hidden", False) or getattr(h, "source", "") == "cron_result":
                    continue
                role = getattr(h, "role", "")
                text = (
                    self._render_history_message_content(h)
                    if role == "user"
                    else (getattr(h, "content", "") or "")
                )
                chunk_msgs.append({"role": role, "content": text})
            self._collect_chunk_digest(
                chunk_msgs,
                0,
                len(chunk_msgs),
                goals,
                conclusions,
                refs,
                endpoints=endpoints,
                findings=findings,
                files=files,
            )
            if tkey not in dropped_tkeys:
                dropped_tkeys.add(tkey)
                state["dropped_turn_keys"].append(tkey)
            surviving_count -= vis_count
            folded += 1

        if not folded:
            return 0
        if len(goals) > 60:
            goals = goals[:10] + goals[-50:]
        state["watermark_generation"] = int(state.get("watermark_generation") or 0) + 1
        state["digest_goals"] = goals
        state["digest_conclusions"] = conclusions[-40:]
        state["digest_refs"] = list(refs)[-100:]
        state["digest_endpoints"] = list(endpoints)[-40:]
        state["digest_findings"] = list(findings)[-40:]
        state["digest_files"] = list(files)[-40:]
        state["frozen_digest"] = self._format_context_digest(
            goals,
            conclusions,
            refs,
            map_snippet=self._target_map_compaction_snippet(),
            endpoints=list(endpoints)[-40:],
            findings=list(findings)[-40:],
            files=list(files)[-40:],
            llm_checkpoint=str(state.get("llm_checkpoint") or ""),
            generation=state["watermark_generation"],
        )
        self._compaction_state = state
        _assistant_debug_log(
            f"[agent-debug] event=history_safety_jump folded_turns={folded} "
            f"remaining_msgs={surviving_count} cap={cap} low_water={low_water}"
        )
        return folded

    def _compact_excluded_tools(self) -> frozenset[str]:
        custom = getattr(self, "_compact_elide_exclude_tools", None)
        if custom:
            return _COMPACT_ELIDE_EXCLUDE_TOOLS | frozenset(str(x) for x in custom)
        return _COMPACT_ELIDE_EXCLUDE_TOOLS

    def _reasoning_replay_policy(
        self,
        thinking_enabled: bool | None = None,
    ) -> tuple[bool, bool]:
        """Return ``(replay_any, replay_all_turns)`` from active AI endpoint config."""
        extra_body: dict[str, Any] = {}
        try:
            cfg = getattr(getattr(self, "ai", None), "config", None)
            raw_extra = getattr(cfg, "extra_body", None)
            if isinstance(raw_extra, dict):
                extra_body = raw_extra
        except Exception:
            extra_body = {}
        replay_all_turns = extra_body.get("replay_reasoning_content_all_turns") is True
        from argusai.core.ai import _openai_should_replay_reasoning_content

        replay_any = _openai_should_replay_reasoning_content(extra_body, thinking_enabled)
        return replay_any, replay_all_turns

    def _annotate_message_identities(
        self,
        messages: list[dict[str, Any]],
    ) -> dict[str, Any]:
        chunks = self._conversation_chunk_ranges(messages)
        user_counts: dict[str, int] = {}
        asst_counts: dict[str, int] = {}
        chunk_keys: list[str] = []
        chunk_by_msg: dict[int, tuple[int, str]] = {}
        for c_idx, (c_start, c_end) in enumerate(chunks):
            first = messages[c_start]
            if first.get("_turn_uid"):
                tkey = str(first["_turn_uid"])
            else:
                raw_text = first.get("content") if first.get("role") == "user" else ""
                clean_text = _strip_digest_block(raw_text, self._DIGEST_BEGIN, self._DIGEST_END)
                tkey = self._next_turn_uid(clean_text, user_counts)
            chunk_keys.append(tkey)
            for mi in range(c_start, c_end):
                chunk_by_msg[mi] = (c_idx, tkey)

        last_real_user_idx = -1
        for idx in range(len(messages) - 1, 0, -1):
            m = messages[idx]
            if m.get("role") == "user" and not m.get("_in_turn"):
                last_real_user_idx = idx
                break

        reasoning_keys: dict[int, str] = {}
        visual_keys: dict[int, str] = {}
        vis_occ_by_turn: dict[str, int] = {}
        for i in range(1, len(messages)):
            m = messages[i]
            _, tkey = chunk_by_msg.get(i, (-1, "turn:pre:0"))
            role = m.get("role")
            if role == "assistant":
                tid = _message_first_tool_id(m)
                if tid:
                    reasoning_keys[i] = f"tc:{tid}"
                elif m.get("_asst_uid"):
                    reasoning_keys[i] = str(m["_asst_uid"])
                elif m.get("reasoning_content"):
                    reasoning_keys[i] = self._next_asst_uid(
                        str(m.get("content") or ""),
                        str(m.get("reasoning_content") or ""),
                        asst_counts,
                    )
            if _has_visual_image_attachments(m):
                v_occ = vis_occ_by_turn.get(tkey, 0)
                vis_occ_by_turn[tkey] = v_occ + 1
                visual_keys[i] = f"vis:{tkey}:{v_occ}:{_visual_message_fp(m)}"

        return {
            "chunks": chunks,
            "chunk_keys": chunk_keys,
            "chunk_by_msg": chunk_by_msg,
            "last_real_user_idx": last_real_user_idx,
            "reasoning_keys": reasoning_keys,
            "visual_keys": visual_keys,
        }

    @staticmethod
    def _evict_visual_message_in_place(messages: list[dict[str, Any]], idx: int) -> bool:
        m = messages[idx]
        atts = list(m.get("attachments") or ())
        if not atts:
            return False
        kept_atts: list[Any] = []
        notes: list[str] = []
        for att in atts:
            if (
                isinstance(att, dict)
                and str(att.get("type") or "image").lower() == "image"
                and (att.get("data_base64") or att.get("data"))
            ):
                notes.append(_visual_attachment_note_for_item(att))
            else:
                kept_atts.append(att)
        if not notes:
            return False
        updated = dict(m)
        if kept_atts:
            updated["attachments"] = kept_atts
        else:
            updated.pop("attachments", None)
        note_text = "\n".join(notes)
        existing_content = updated.get("content")
        if isinstance(existing_content, str):
            if m.get("_in_turn") and not kept_atts:
                updated["content"] = note_text
            elif existing_content.strip():
                updated["content"] = existing_content.rstrip() + "\n" + note_text
            else:
                updated["content"] = note_text
        elif existing_content is None:
            updated["content"] = note_text
        elif isinstance(existing_content, list):
            updated["content"] = [*existing_content, {"type": "text", "text": note_text}]
        messages[idx] = updated
        return True

    def _apply_compaction_state_in_place(
        self,
        messages: list[dict[str, Any]],
        *,
        thinking_enabled: bool | None = None,
        apply_digest: bool = True,
    ) -> dict[str, Any]:
        """Deterministically re-apply the persisted compaction state on ``messages``."""
        state = self._get_compaction_state()
        meta = self._annotate_message_identities(messages)
        replay_any, replay_all_turns = self._reasoning_replay_policy(thinking_enabled)

        elided_ids = {str(x).strip() for x in state.get("elided_tool_call_ids") or () if str(x).strip()}
        stripped_rkeys = {str(x) for x in state.get("stripped_reasoning_keys") or () if x}
        evicted_vkeys = {str(x) for x in state.get("evicted_visual_keys") or () if x}
        dropped_tkeys = {str(x) for x in state.get("dropped_turn_keys") or () if x}

        last_real_user_idx = meta["last_real_user_idx"]
        chunks: list[tuple[int, int]] = meta["chunks"]
        chunk_keys: list[str] = meta["chunk_keys"]
        reasoning_keys: dict[int, str] = meta["reasoning_keys"]
        visual_keys: dict[int, str] = meta["visual_keys"]
        call_names = _tool_name_by_call_id(messages)
        excluded = self._compact_excluded_tools()

        # 1. Per-message reductions driven strictly by persisted watermark state.
        for i in range(1, len(messages)):
            m = messages[i]
            role = m.get("role")
            if role == "assistant" and "reasoning_content" in m:
                strip_now = False
                if not replay_any:
                    strip_now = True
                elif not replay_all_turns and i < last_real_user_idx:
                    rkey = reasoning_keys.get(i, "")
                    if rkey and rkey in stripped_rkeys:
                        strip_now = True
                if strip_now:
                    copied = dict(m)
                    del copied["reasoning_content"]
                    messages[i] = copied
            elif role == "tool" and elided_ids:
                tid = str(messages[i].get("tool_call_id") or "").strip()
                if tid in elided_ids and call_names.get(tid, "") not in excluded:
                    self._elide_tool_results(messages, (i,))
            vkey = visual_keys.get(i, "")
            if vkey and vkey in evicted_vkeys:
                self._evict_visual_message_in_place(messages, i)

        # 2. Drop whole prior user turns folded into frozen_digest, remapping
        # pre-drop identity metadata to exact post-drop indices.
        if dropped_tkeys and len(chunks) > 1:
            kept_indices = list(range(len(messages)))
            dropped_chunk_indices: set[int] = set()
            to_drop: list[tuple[int, int]] = []
            for c_idx in range(len(chunks) - 1):
                if chunk_keys[c_idx] in dropped_tkeys:
                    dropped_chunk_indices.add(c_idx)
                    to_drop.append(chunks[c_idx])
            if to_drop:
                for start, end in reversed(to_drop):
                    self._drop_range_in_place(messages, start, end)
                    del kept_indices[start:end]
                old_to_new = {old_i: new_i for new_i, old_i in enumerate(kept_indices)}
                new_chunks: list[tuple[int, int]] = []
                new_chunk_keys: list[str] = []
                new_chunk_by_msg: dict[int, tuple[int, str]] = {}
                for c_idx, (s, e) in enumerate(chunks):
                    if c_idx in dropped_chunk_indices:
                        continue
                    ns = old_to_new[s]
                    ne = old_to_new[e - 1] + 1
                    new_c_idx = len(new_chunks)
                    new_chunks.append((ns, ne))
                    tkey = chunk_keys[c_idx]
                    new_chunk_keys.append(tkey)
                    for mi in range(ns, ne):
                        new_chunk_by_msg[mi] = (new_c_idx, tkey)
                meta = {
                    "chunks": new_chunks,
                    "chunk_keys": new_chunk_keys,
                    "chunk_by_msg": new_chunk_by_msg,
                    "last_real_user_idx": old_to_new.get(last_real_user_idx, -1),
                    "reasoning_keys": {
                        old_to_new[oi]: rk for oi, rk in reasoning_keys.items() if oi in old_to_new
                    },
                    "visual_keys": {
                        old_to_new[oi]: vk for oi, vk in visual_keys.items() if oi in old_to_new
                    },
                }

        # 3. Re-attach the frozen digest string verbatim (never recomputed here).
        if apply_digest:
            frozen = str(state.get("frozen_digest") or "")
            if frozen:
                self._prepend_context_digest_in_place(messages, frozen)
        return meta

    @staticmethod
    def _current_turn_tool_rounds(messages: list[dict[str, Any]], start: int) -> list[tuple[int, int]]:
        rounds: list[tuple[int, int]] = []
        i = start
        while i < len(messages) - 1:
            if messages[i].get("role") != "assistant" or messages[i + 1].get("role") != "tool":
                i += 1
                continue
            end = i + 2
            while end < len(messages) and messages[end].get("role") == "tool":
                end += 1
            while (
                end < len(messages)
                and messages[end].get("role") == "user"
                and messages[end].get("_in_turn")
            ):
                end += 1
            rounds.append((i, end))
            i = end
        return rounds

    @staticmethod
    def _compaction_atomic_groups(messages: list[dict[str, Any]]) -> list[tuple[int, int]]:
        groups: list[tuple[int, int]] = []
        i = 1
        while i < len(messages):
            if (
                messages[i].get("role") == "assistant"
                and i + 1 < len(messages)
                and messages[i + 1].get("role") == "tool"
            ):
                end = i + 2
                while end < len(messages) and messages[end].get("role") == "tool":
                    end += 1
                while (
                    end < len(messages)
                    and messages[end].get("role") == "user"
                    and messages[end].get("_in_turn")
                ):
                    end += 1
                groups.append((i, end))
                i = end
            else:
                groups.append((i, i + 1))
                i += 1
        return groups

    def _compact_messages_with_watermark_in_place(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        thinking_enabled: bool | None = None,
    ) -> int:
        """Single cache-friendly watermark compaction coordinator.

        Between triggers (``<= R``) this strictly re-applies the already
        persisted compaction state so the prompt prefix stays byte-identical.
        When estimated wire bytes exceed ``R``, ONE compaction event advances
        the persisted watermark (eliding older tool results, stripping older
        prior-turn reasoning, replacing older visual attachments, and folding
        whole older user turns if still above low-water target ``T = R * 0.60``).
        """
        orig_messages = list(messages)
        orig_by_tid: dict[str, dict[str, Any]] = {
            str(m.get("tool_call_id") or "").strip(): m
            for m in orig_messages
            if m.get("role") == "tool" and m.get("tool_call_id")
        }
        self._apply_compaction_state_in_place(
            messages,
            thinking_enabled=thinking_enabled,
            apply_digest=True,
        )

        ratio = _DEFAULT_COMPACT_RATIO
        try:
            if hasattr(self, "_auto_compact_ratio"):
                ratio = float(self._auto_compact_ratio())
        except Exception:
            ratio = _DEFAULT_COMPACT_RATIO
        if ratio <= 0:
            return 0

        window_tokens = self._context_window_tokens()
        trigger_bytes = max(4096, int(window_tokens * ratio * 4))
        total_now, _, _ = self._prompt_size_bytes(messages, tools)
        if total_now <= trigger_bytes:
            return 0

        target_bytes = max(4096, int(window_tokens * ratio * _COMPACT_TARGET_FACTOR * 4))
        target_bytes = min(target_bytes, trigger_bytes)

        # Rebuild from the un-digested pre-apply snapshot so chunk matching and
        # frozen digest updates never double-prefix messages[1].
        work = list(orig_messages)
        meta = self._apply_compaction_state_in_place(
            work,
            thinking_enabled=thinking_enabled,
            apply_digest=False,
        )
        state = self._get_compaction_state()
        frozen = str(state.get("frozen_digest") or "")
        digest_bytes = _utf8_size(frozen) if frozen else 0

        chunks: list[tuple[int, int]] = meta["chunks"]
        chunk_keys: list[str] = meta["chunk_keys"]
        last_real_user_idx: int = meta["last_real_user_idx"]
        reasoning_keys: dict[int, str] = meta["reasoning_keys"]
        visual_keys: dict[int, str] = meta["visual_keys"]
        replay_any, replay_all_turns = self._reasoning_replay_policy(thinking_enabled)

        tool_indices = [i for i, m in enumerate(work) if m.get("role") == "tool"]
        latest_batch_start = _latest_batch_start(work, tool_indices)
        keep_last = self._tool_result_keep_last()
        if keep_last <= 0:
            protected_tool_indices = set(tool_indices)
        else:
            protected_tool_indices = set(tool_indices[-keep_last:]) | {
                i for i in tool_indices if i >= latest_batch_start
            }

        # Protect the current turn's newest round(s) and its user prompt.
        protect_visual_from = len(work)
        if chunks:
            cur_rounds = self._current_turn_tool_rounds(work, chunks[-1][0])
            if cur_rounds:
                keep_n = min(_COMPACT_RECENT_TURNS_PROTECTED_ROUNDS, len(cur_rounds))
                protect_visual_from = cur_rounds[-keep_n][0]
                if tool_indices:
                    protect_visual_from = min(protect_visual_from, latest_batch_start)
            elif last_real_user_idx >= 0:
                protect_visual_from = last_real_user_idx
        elif tool_indices:
            protect_visual_from = latest_batch_start

        call_names = _tool_name_by_call_id(work)
        excluded = self._compact_excluded_tools()
        elided_set = set(state["elided_tool_call_ids"])
        stripped_set = set(state["stripped_reasoning_keys"])
        evicted_set = set(state["evicted_visual_keys"])

        est_total = self._prompt_size_bytes(work, tools)[0] + digest_bytes
        saved_phase1 = 0

        # Phase 1: sweep atomic message/round groups chronologically up to the
        # protected tail until reaching low-water target T (O(N) delta updates).
        for g_start, g_end in self._compaction_atomic_groups(work):
            if est_total <= target_bytes:
                break
            for i in range(g_start, g_end):
                old_msg = work[i]
                changed = False
                role = old_msg.get("role")
                if (
                    role == "assistant"
                    and "reasoning_content" in old_msg
                    and replay_any
                    and not replay_all_turns
                    and i < last_real_user_idx
                ):
                    rkey = reasoning_keys.get(i, "")
                    copied = dict(old_msg)
                    del copied["reasoning_content"]
                    work[i] = copied
                    if rkey and rkey not in stripped_set:
                        stripped_set.add(rkey)
                        state["stripped_reasoning_keys"].append(rkey)
                    changed = True
                elif role == "tool" and i not in protected_tool_indices:
                    tid = str(old_msg.get("tool_call_id") or "").strip()
                    if call_names.get(tid, "") not in excluded:
                        saved = self._elide_tool_results(work, (i,))
                        if saved > 0 or str(work[i].get("content") or "").startswith('{"_elided"'):
                            saved_phase1 += saved
                            if tid and tid not in elided_set:
                                elided_set.add(tid)
                                state["elided_tool_call_ids"].append(tid)
                            changed = True
                if (
                    _has_visual_image_attachments(work[i])
                    and i != last_real_user_idx
                    and i < protect_visual_from
                ):
                    vkey = visual_keys.get(i, "")
                    if self._evict_visual_message_in_place(work, i):
                        if vkey and vkey not in evicted_set:
                            evicted_set.add(vkey)
                            state["evicted_visual_keys"].append(vkey)
                        changed = True
                if changed:
                    delta = _message_prompt_size_bytes(old_msg) - _message_prompt_size_bytes(work[i])
                    est_total -= delta

        # Phase 2: if still above T, fold whole old user turns into frozen_digest.
        dropped_any_turns = 0
        if est_total > target_bytes and len(chunks) > 1:
            goals = list(state.get("digest_goals") or ())
            conclusions = list(state.get("digest_conclusions") or ())
            refs: dict[str, None] = dict.fromkeys(str(r) for r in (state.get("digest_refs") or ()))
            endpoints: dict[str, None] = dict.fromkeys(str(x) for x in (state.get("digest_endpoints") or ()))
            findings: dict[str, None] = dict.fromkeys(str(x) for x in (state.get("digest_findings") or ()))
            files: dict[str, None] = dict.fromkeys(str(x) for x in (state.get("digest_files") or ()))
            map_snippet: str | None = None
            dropped_ranges: list[tuple[int, int]] = []
            folded_llm_excerpts: list[str] = []
            remaining_work_bytes = est_total - digest_bytes
            candidate_digest = frozen
            next_gen = int(state.get("watermark_generation") or 0) + 1

            for c_idx in range(len(chunks) - 1):
                c_start, c_end = chunks[c_idx]
                tkey = chunk_keys[c_idx]
                collect_slice = [
                    orig_by_tid.get(str(msg.get("tool_call_id") or "").strip(), msg)
                    if msg.get("role") == "tool"
                    else msg
                    for msg in work[c_start:c_end]
                ]
                self._collect_chunk_digest(
                    collect_slice,
                    0,
                    len(collect_slice),
                    goals,
                    conclusions,
                    refs,
                    endpoints=endpoints,
                    findings=findings,
                    files=files,
                )
                folded_llm_excerpts.append(self._summarize_chunk_for_llm_checkpoint(collect_slice))
                if tkey not in state["dropped_turn_keys"]:
                    state["dropped_turn_keys"].append(tkey)
                dropped_ranges.append((c_start, c_end))
                dropped_any_turns += 1
                remaining_work_bytes -= self._prompt_size_bytes(work[c_start:c_end])[0]
                if remaining_work_bytes <= target_bytes or c_idx == len(chunks) - 2:
                    if map_snippet is None:
                        map_snippet = self._target_map_compaction_snippet()
                    candidate_digest = self._format_context_digest(
                        goals,
                        conclusions,
                        refs,
                        map_snippet=map_snippet,
                        endpoints=list(endpoints)[-40:],
                        findings=list(findings)[-40:],
                        files=list(files)[-40:],
                        llm_checkpoint=str(state.get("llm_checkpoint") or ""),
                        generation=next_gen,
                    )
                    new_digest_bytes = _utf8_size(candidate_digest) if candidate_digest else 0
                    if remaining_work_bytes + new_digest_bytes <= target_bytes:
                        break

            if dropped_ranges:
                for s, e in reversed(dropped_ranges):
                    self._drop_range_in_place(work, s, e)
                if len(goals) > 60:
                    goals = goals[:10] + goals[-50:]
                state["watermark_generation"] = next_gen
                state["digest_goals"] = goals
                state["digest_conclusions"] = conclusions[-40:]
                state["digest_refs"] = list(refs)[-100:]
                state["digest_endpoints"] = list(endpoints)[-40:]
                state["digest_findings"] = list(findings)[-40:]
                state["digest_files"] = list(files)[-40:]
                state["frozen_digest"] = candidate_digest
                if folded_llm_excerpts:
                    state["_pending_llm_checkpoint_input"] = "\n---\n".join(
                        ex for ex in folded_llm_excerpts if ex
                    )[:12000]
                frozen = candidate_digest

        if frozen:
            self._prepend_context_digest_in_place(work, frozen)

        messages[:] = work
        self._compaction_state = state
        self._sync_elided_ids_from_state()
        after_bytes = self._prompt_size_bytes(messages, tools)[0]
        _assistant_debug_log(
            f"[agent-debug] event=watermark_compact before_bytes={total_now} "
            f"after_bytes={after_bytes} trigger_bytes={trigger_bytes} target_bytes={target_bytes} "
            f"ratio={ratio} dropped_turns={dropped_any_turns} "
            f"elided_total={len(state['elided_tool_call_ids'])} "
            f"stripped_reasoning={len(state['stripped_reasoning_keys'])} "
            f"evicted_visuals={len(state['evicted_visual_keys'])}"
        )
        log.info(
            "AI call: watermark compaction ran before=%d after=%d target=%d dropped_turns=%d",
            total_now,
            after_bytes,
            target_bytes,
            dropped_any_turns,
        )
        return max(0, total_now - after_bytes)


    def _visible_context_bytes(self) -> int:
        """UTF-8 size of the transcript currently sitting in this session."""
        return estimate_visible_context_bytes(
            getattr(self, "history", None),
            memory_summary=getattr(self, "memory_summary", ""),
            system_catalog=getattr(self, "_prompt_system_catalog", ""),
        )

    def estimate_current_context_size(self) -> tuple[int, int]:
        """Current context fill for the composer ring (Cursor-style)."""
        last_input, last_output = _usage_input_tokens(getattr(self, "last_token_usage", None))
        return combine_context_size(
            history_bytes=self._visible_context_bytes(),
            last_prompt_bytes=int(getattr(self, "last_prompt_bytes", 0) or 0),
            last_prompt_history_bytes=int(getattr(self, "last_prompt_history_bytes", 0) or 0),
            last_input_tokens=last_input,
            last_output_tokens=last_output,
        )

    def _prompt_size_bytes(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> tuple[int, int, int]:
        msg_bytes = 0
        tool_bytes = 0
        for m in messages:
            msg_bytes += _message_prompt_size_bytes(m)
        if tools:
            try:
                tool_bytes = len(json.dumps(tools, ensure_ascii=False, default=str).encode("utf-8", errors="ignore"))
            except Exception:
                tool_bytes = 0
        return msg_bytes + tool_bytes, msg_bytes, tool_bytes


    @classmethod
    def _native_model_limits(
        cls,
        endpoints: Iterable[Any],
        selection: dict[str, str] | None,
    ) -> tuple[int, int]:
        """Resolve ``(context_window, max_output_tokens)`` without selecting a new model."""
        from argusai.core.ai_model_limits import resolve_endpoint_model_limits

        enabled = [ep for ep in endpoints if getattr(ep, "enabled", True)]
        if not enabled:
            return 0, 0
        if selection and selection.get("endpoint_key") and selection.get("model"):
            for ep in enabled:
                if cls.native_endpoint_key(ep) == selection["endpoint_key"]:
                    return resolve_endpoint_model_limits(ep, selection["model"])
            return 0, 0
        primary = max(enabled, key=lambda ep: int(getattr(ep, "priority", 0) or 0))
        return resolve_endpoint_model_limits(primary)

    @classmethod
    def _native_context_window(cls, endpoints: Iterable[Any], selection: dict[str, str] | None) -> int:
        """Resolve a live or stored conversation's model without selecting a new one."""
        return cls._native_model_limits(endpoints, selection)[0]

    def _context_window_tokens(self) -> int:
        api = getattr(getattr(self, "registry", None), "api", None)
        selection = getattr(self, "native_model_selection", None)
        try:
            settings = api.settings_mgr.get() if api is not None else None
            value = self._native_context_window(getattr(settings, "ai_endpoints", None) or [], selection)
            if value > 0:
                return value
        except Exception:
            pass
        try:
            endpoints = getattr(self.ai, "endpoints", None)
            if callable(endpoints):
                endpoints = endpoints()
            value = self._native_context_window(endpoints or [], selection)
            if value > 0:
                return value
        except Exception:
            pass
        try:
            value = int(getattr(getattr(self.ai, "config", None), "context_window", 0) or 0)
            if value > 0:
                return value
        except Exception:
            pass
        return 131072

    def _resolved_endpoint_output_tokens(self, active_window: int) -> int:
        """Return configured endpoint output token limit if it matches ``active_window``."""
        api = getattr(getattr(self, "registry", None), "api", None)
        selection = getattr(self, "native_model_selection", None)
        try:
            settings = api.settings_mgr.get() if api is not None else None
            win, out = self._native_model_limits(getattr(settings, "ai_endpoints", None) or [], selection)
            if win > 0 and win == active_window and out > 0:
                return out
        except Exception:
            pass
        try:
            endpoints = getattr(self.ai, "endpoints", None)
            if callable(endpoints):
                endpoints = endpoints()
            win, out = self._native_model_limits(endpoints or [], selection)
            if win > 0 and win == active_window and out > 0:
                return out
        except Exception:
            pass
        try:
            cfg = getattr(self.ai, "config", None)
            win = int(getattr(cfg, "context_window", 0) or 0)
            out = int(getattr(cfg, "max_tokens", 0) or 0)
            if win > 0 and win == active_window and out > 0:
                return out
        except Exception:
            pass
        return 0

    def _prompt_budget_bytes(self) -> int:
        """Emergency hard ceiling consistent with compaction trigger ``R``.

        - Watermark trigger ``R``: ``assistant.auto_compact_ratio`` (default 0.60, 0=disabled).
        - Low-water target ``T``: ``R * 0.60`` (default 0.36).
        - Hard ceiling: ``max(0.70, min(0.95, R + 0.10))`` of context window
          (never below ``R``, and never above ``window - endpoint_max_output``
          when the active endpoint exposes matching limits).
        """
        window_tokens = self._context_window_tokens()
        ratio = _DEFAULT_COMPACT_RATIO
        try:
            if hasattr(self, "_auto_compact_ratio"):
                ratio = float(self._auto_compact_ratio())
        except Exception:
            ratio = _DEFAULT_COMPACT_RATIO
        hard_ratio = max(0.70, min(0.95, (ratio if ratio > 0 else 0.70) + 0.10))
        hard_bytes = int(window_tokens * hard_ratio * 4)
        max_output = self._resolved_endpoint_output_tokens(window_tokens)
        if max_output > 0 and max_output < window_tokens:
            hard_bytes = min(hard_bytes, max(4096, (window_tokens - max_output) * 4))
        return max(4096, hard_bytes)


    def _tool_result_preview(self, content: str, limit: int) -> str:
        """Fit a marked head/tail preview including both layers of JSON escaping."""
        hint = self._tool_result_hint(content, flag="_truncated")
        # Leave room for the actual observation, even with many metadata fields.
        while len(hint) > 2 and _encoded_content_bytes(json.dumps(hint, ensure_ascii=False)) > limit // 2:
            hint.popitem()
        low, high = 0, min(len(content), limit)
        best = content
        while low <= high:
            n = (low + high) // 2
            head = (n + 1) // 2
            excerpt = content[:head] + "\n…\n" + content[len(content) - (n - head):]
            candidate = json.dumps({**hint, "preview": excerpt}, ensure_ascii=False)
            if _encoded_content_bytes(candidate) <= limit:
                best = candidate
                low = n + 1
            else:
                high = n - 1
        return best

    def _fit_latest_tool_results(
        self, messages: list[dict[str, Any]], excess: int,
    ) -> int:
        """Keep small results whole and share remaining bytes among large siblings."""
        indices = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        start = _latest_batch_start(messages, indices)
        sizes = sorted(
            (_encoded_content_bytes(messages[i]["content"]), i)
            for i in indices if i >= start and isinstance(messages[i].get("content"), str)
        )
        remaining = sum(size for size, _ in sizes) - excess
        saved = 0
        for pos, (size, i) in enumerate(sizes):
            # If the fixed prefix alone exhausts the estimate, keep a minimal
            # observation and let the existing over-budget diagnostic fire.
            limit = max(256, remaining // (len(sizes) - pos))
            if size > limit:
                preview = self._tool_result_preview(messages[i]["content"], limit)
                messages[i] = {**messages[i], "content": preview}
                kept = _encoded_content_bytes(preview)
                saved += size - kept
                size = kept
            remaining -= size
        return saved


    def _conversation_chunk_ranges(self, messages: list[dict[str, Any]]) -> list[tuple[int, int]]:
        """Return ranges after system, grouped by user turn.

        Dropping a whole user-turn chunk preserves assistant/tool pairing for
        the remaining chunks. The last chunk is the active turn and is never
        dropped by the budgeter.
        """
        chunks: list[tuple[int, int]] = []
        start: int | None = None
        for i in range(1, len(messages)):
            # Internal continuation prompts and visual tool attachments also
            # use role=user on the wire. They belong to the preceding turn.
            if messages[i].get("role") == "user" and not messages[i].get("_in_turn"):
                if start is not None:
                    chunks.append((start, i))
                start = i
            elif start is None:
                start = i
        if start is not None:
            chunks.append((start, len(messages)))
        return chunks


    def _drop_range_in_place(self, messages: list[dict[str, Any]], start: int, end: int) -> None:
        del messages[start:end]

    def _older_tool_rounds(self, messages: list[dict[str, Any]], start: int) -> Iterable[tuple[int, int]]:
        """Yield complete assistant/result groups except the newest one."""
        previous = None
        i = start
        while i < len(messages) - 1:
            if messages[i].get("role") != "assistant" or messages[i + 1].get("role") != "tool":
                i += 1
                continue
            if previous is not None:
                yield previous
            end = i + 2
            while end < len(messages) and messages[end].get("role") == "tool":
                end += 1
            while (
                end < len(messages)
                and messages[end].get("role") == "user"
                and messages[end].get("_in_turn")
            ):
                end += 1
            previous = (i, end)
            i = end

    # -- Session-level auto-compact (Loom22 §12.6) ----------------------------
    #
    # The final budgeter used to *hard-drop* the oldest conversation chunks
    # when over budget — the task intent, intermediate conclusions and the
    # artifact_ref recovery paths in those turns fell out of context entirely
    # (only ``search_memory`` could claw them back, and the model rarely thinks
    # to). Loom22 §12.6 says: summarise *before* dropping, and replace the raw
    # turns with a structured digest so the task stays executable in-context.
    #
    # We do this *deterministically* (no extra LLM call): the budgeter is the
    # synchronous "about to hit the API hard limit" guard on the hot path, and
    # firing a network round-trip from inside it would add latency, a failure
    # mode and recursion risk. A deterministic extract is also idempotent — the
    # same dropped history yields byte-identical digest text — which is exactly
    # what §12.6 asks for so the digest doesn't thrash the §12.5 prompt cache.

    _DIGEST_REF_KEYS = (
        "artifact_ref", "artifact_refs", "case_id", "finding_uid", "evidence_ref",
        "interaction_ref", "interaction_refs", "job_id", "oracle_id", "task_id",
    )
    _DIGEST_FILE_KEYS = (
        "relative_path", "snippet_path", "output_dir", "stdout_path", "stderr_path",
    )
    _DIGEST_FINDING_KEYS = (
        "severity", "title", "status_code", "error_code", "vuln_type", "cwe",
    )
    _DIGEST_URL_RE = re.compile(r"https?://[^\s\"'<>)\]`]{4,140}")
    _DIGEST_ROUTE_RE = re.compile(
        r"(?<![A-Za-z0-9_])/(?:api|v\d+|admin|auth|login|graphql|files|upload|ws)(?:/[A-Za-z0-9_.\-{}:%]+){1,6}"
    )
    _DIGEST_AUTH_KV_RE = re.compile(
        r"(?i)\b(authorization|cookie|set-cookie|x-api-key|x-auth-token|access_token|refresh_token|jwt|session[_-]?id|csrf[\w-]*)\s*[:=]\s*([^\s,;\"'}{]+)"
    )
    _DIGEST_BEGIN = "[早期对话已压缩为摘要（完整记录在会话历史中，可用 search_memory / artifact_read 找回）]"
    _DIGEST_END = "[摘要结束]"

    @classmethod
    def _extract_structured_digest_facts(
        cls,
        text: str,
        *,
        endpoints: dict[str, None] | None = None,
        findings: dict[str, None] | None = None,
    ) -> None:
        if not text:
            return
        sample = text[:6000]
        if endpoints is not None:
            for m in cls._DIGEST_URL_RE.finditer(sample):
                u = m.group(0).rstrip(".,;:)")
                if not u.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".woff", ".woff2", ".css")):
                    endpoints[u[:120]] = None
            for m in cls._DIGEST_ROUTE_RE.finditer(sample):
                endpoints[m.group(0)[:100]] = None
        if findings is not None:
            for m in cls._DIGEST_AUTH_KV_RE.finditer(sample):
                k_name = m.group(1)
                val = m.group(2)
                masked = val if len(val) <= 6 else f"{val[:4]}…<{len(val)}chars>"
                findings[f"auth:{k_name}={masked}"] = None

    @classmethod
    def _summarize_chunk_for_llm_checkpoint(cls, slice_msgs: list[dict[str, Any]]) -> str:
        parts: list[str] = []
        for m in slice_msgs:
            role = str(m.get("role") or "")
            raw = m.get("content")
            if role == "user" and isinstance(raw, str):
                ctx_chars = int(m.get("_prompt_ctx_chars") or 0)
                if ctx_chars > 0 and len(raw) >= ctx_chars:
                    raw = raw[: len(raw) - ctx_chars]
                raw = _strip_digest_block(raw, cls._DIGEST_BEGIN, cls._DIGEST_END).strip()
            text = raw.strip() if isinstance(raw, str) else ""
            if not text or m.get("_in_turn"):
                continue
            # Mask long bearer/cookie values before sending to checkpoint summarizer.
            safe = cls._DIGEST_AUTH_KV_RE.sub(
                lambda match: f"{match.group(1)}={match.group(2)[:4]}…<redacted>",
                text[:1200],
            )
            parts.append(f"[{role}] {safe}")
        return "\n".join(parts)[:3000]

    def _collect_chunk_digest(
        self,
        messages: list[dict[str, Any]],
        start: int,
        end: int,
        goals: list[str],
        conclusions: list[str],
        refs: dict[str, None],
        *,
        endpoints: dict[str, None] | None = None,
        findings: dict[str, None] | None = None,
        files: dict[str, None] | None = None,
    ) -> None:
        """Pull the task-critical gist out of one dropped user-turn chunk."""
        for m in messages[start:end]:
            role = m.get("role")
            content = m.get("content")
            if role == "user" and isinstance(content, str):
                ctx_chars = int(m.get("_prompt_ctx_chars") or 0)
                if ctx_chars > 0 and len(content) >= ctx_chars:
                    content = content[: len(content) - ctx_chars]
            text = content.strip() if isinstance(content, str) else ""
            if role == "user":
                if not text or m.get("_in_turn"):
                    continue
                if text.startswith(self._DIGEST_BEGIN):
                    # Preserve earlier persisted digest items when folding a chunk
                    # that already hosts a frozen digest block.
                    state = getattr(self, "_compaction_state", None)
                    if isinstance(state, dict):
                        for g in state.get("digest_goals") or ():
                            if g and g not in goals:
                                goals.append(g)
                        for c in state.get("digest_conclusions") or ():
                            if c and c not in conclusions:
                                conclusions.append(c)
                        for r in state.get("digest_refs") or ():
                            if r:
                                refs[str(r)] = None
                        if endpoints is not None:
                            for ep in state.get("digest_endpoints") or ():
                                if ep:
                                    endpoints[str(ep)] = None
                        if findings is not None:
                            for fd in state.get("digest_findings") or ():
                                if fd:
                                    findings[str(fd)] = None
                        if files is not None:
                            for fl in state.get("digest_files") or ():
                                if fl:
                                    files[str(fl)] = None
                    text = _strip_digest_block(text, self._DIGEST_BEGIN, self._DIGEST_END).strip()
                if text:
                    try:
                        from .engagement import is_greenlight_seed_text

                        if is_greenlight_seed_text(text):
                            continue
                    except Exception:
                        pass
                    goals.append(text[:200])
                    self._extract_structured_digest_facts(text, endpoints=endpoints, findings=findings)
            elif role == "assistant":
                if text:
                    self._extract_structured_digest_facts(text, endpoints=endpoints, findings=findings)
                    non_empty = [ln.strip() for ln in text.splitlines() if ln.strip()]
                    if non_empty:
                        head_line = non_empty[0][:160]
                        if head_line not in conclusions:
                            conclusions.append(head_line)
                        for ln in non_empty[1:12]:
                            if ln.startswith(("-", "*", "•", "1.", "2.", "3.", "###", "##")) and len(ln) >= 8:
                                item = ln[:160]
                                if item not in conclusions:
                                    conclusions.append(item)
                    else:
                        conclusions.append(text[:160])
            elif role == "tool" and text:
                payload = text
                self._extract_structured_digest_facts(payload, endpoints=endpoints, findings=findings)
                try:
                    obj = json.loads(payload)
                except Exception:
                    obj = None
                if isinstance(obj, dict):
                    for k in self._DIGEST_REF_KEYS:
                        if k not in obj:
                            continue
                        v = obj[k]
                        if isinstance(v, (list, tuple)):
                            for item in list(v)[:3]:
                                refs[f"{k}={str(item)[:80]}"] = None
                        elif v not in (None, "", []):
                            refs[f"{k}={str(v)[:80]}"] = None
                    if files is not None:
                        for fk in self._DIGEST_FILE_KEYS:
                            fv = obj.get(fk)
                            if isinstance(fv, str) and fv.strip():
                                files[fv.strip()[:100]] = None
                    if findings is not None:
                        parts_f: list[str] = []
                        for dk in self._DIGEST_FINDING_KEYS:
                            dv = obj.get(dk)
                            if dv not in (None, "", [], {}):
                                parts_f.append(f"{dk}={str(dv)[:60]}")
                        if parts_f:
                            findings[", ".join(parts_f)[:140]] = None
                    if endpoints is not None:
                        for uk in ("url", "target_url", "final_url", "endpoint"):
                            uv = obj.get(uk)
                            if isinstance(uv, str) and uv.strip().startswith(("http://", "https://", "/")):
                                endpoints[uv.strip()[:120]] = None

    def _target_map_compaction_snippet(self) -> str:
        cid = str(getattr(self, "current_case_id", "") or "").strip()
        reg = getattr(self, "registry", None)
        api = getattr(reg, "api", None) if reg is not None else None
        if not (cid and api):
            return ""
        try:
            from argusai.core.tools.case_mcp import _resolve_case_store
            from argusai.core.workspace.target_map import build_target_map_view

            case_data = _resolve_case_store(api).get_case(cid)
            view = build_target_map_view(case_data, include_mindmap=False)
            if view.get("has_map") and view.get("digest"):
                return f"{view['digest']}\n(可用 target_map_get 查看完整目标脑图与关系)"
        except Exception:
            pass
        return ""

    def _active_todos_digest_lines(self) -> list[str]:
        raw_todos = getattr(self, "todos", None) or ()
        if not raw_todos:
            return []
        flatten = getattr(self, "_flatten_todos", None)
        items = flatten(raw_todos) if callable(flatten) else raw_todos
        out: list[str] = []
        for item in list(items)[:10]:
            if not isinstance(item, dict):
                continue
            status = str(item.get("status") or "pending")
            title = str(item.get("content") or item.get("title") or "").strip()
            if title and status != "cancelled":
                out.append(f"[{status}] {title[:100]}")
        return out

    def _format_context_digest(
        self,
        goals: list[str],
        conclusions: list[str],
        refs: dict[str, None],
        *,
        cap: int = 4200,
        map_snippet: str | None = None,
        endpoints: list[str] | None = None,
        findings: list[str] | None = None,
        files: list[str] | None = None,
        llm_checkpoint: str = "",
        generation: int = 0,
    ) -> str:
        if map_snippet is None:
            map_snippet = self._target_map_compaction_snippet()
        todo_lines = self._active_todos_digest_lines()
        ep_list = [str(x) for x in (endpoints or ()) if str(x).strip()]
        fd_list = [str(x) for x in (findings or ()) if str(x).strip()]
        fl_list = [str(x) for x in (files or ()) if str(x).strip()]
        clean_llm = str(llm_checkpoint or "").strip()
        if not (goals or conclusions or refs or map_snippet or ep_list or fd_list or fl_list or clean_llm):
            return ""
        gen_attr = f' generation="{int(generation)}"' if int(generation or 0) > 0 else ""
        lines = [self._DIGEST_BEGIN, f"<compaction_checkpoint{gen_attr}>"]
        if goals:
            lines.append("目标:")
            lines.extend(f"- {g}" for g in goals)
        if clean_llm:
            lines.append("跨水位检查点摘要:")
            lines.append(clean_llm[:1200])
        if map_snippet:
            lines.append("目标资产与关系图:")
            lines.append(map_snippet)
        if ep_list:
            lines.append("已发现接口与端点:")
            lines.extend(f"- {ep}" for ep in ep_list[-15:])
        if fd_list:
            lines.append("关键状态/发现/鉴权线索:")
            lines.extend(f"- {fd}" for fd in fd_list[-12:])
        if fl_list:
            lines.append("工作区文件与脚本:")
            lines.extend(f"- {fl}" for fl in fl_list[-12:])
        if todo_lines:
            lines.append("当前任务计划:")
            lines.extend(f"- {td}" for td in todo_lines)
        if conclusions:
            lines.append("进展/结论:")
            lines.extend(f"- {c}" for c in conclusions[-8:])
        if refs:
            lines.append("关键产物:")
            lines.extend(f"- {r}" for r in list(refs)[:20])
        lines.append("</compaction_checkpoint>")
        lines.append(self._DIGEST_END)
        block = "\n".join(lines)
        if len(block) > cap:
            suffix = "…\n</compaction_checkpoint>\n" + self._DIGEST_END
            block = block[: max(0, cap - len(suffix))] + suffix
        return block + "\n\n"

    async def _maybe_enrich_compaction_checkpoint_with_llm(
        self,
        messages: list[dict[str, Any]],
    ) -> bool:
        """Synthesize & freeze a one-shot LLM checkpoint summary strictly at watermark fold moments."""
        state = self._get_compaction_state()
        pending_input = str(state.pop("_pending_llm_checkpoint_input", "") or "").strip()
        if not pending_input:
            return False
        enabled_fn = getattr(self, "_compact_llm_checkpoint_enabled", None)
        if not (callable(enabled_fn) and enabled_fn()):
            return False
        ai = getattr(self, "ai", None)
        if ai is None or not hasattr(ai, "chat"):
            return False

        prev_ckpt = str(state.get("llm_checkpoint") or "").strip()
        prompt_parts = []
        if prev_ckpt:
            prompt_parts.append(f"[上一版检查点摘要]\n{prev_ckpt}\n")
        prompt_parts.append(f"[本次新折叠的历史轮次摘录]\n{pending_input}")
        synth_messages = [
            {
                "role": "system",
                "content": (
                    "你是安全审计与逆向 Agent 的上下文检查点归纳器。请将输入的历史轮次合并为高密度中文检查点（严格 <= 600 字，纯条目，禁止寒暄）：\n"
                    "1. 鉴权与会话线索（仅保留 Header/Cookie/参数键名与状态，严禁编造）\n"
                    "2. 核心接口与签名参数\n"
                    "3. 已验证发现与关键结论\n"
                    "4. 已排除死路与待继续事项"
                ),
            },
            {"role": "user", "content": "\n".join(prompt_parts)},
        ]
        try:
            import asyncio

            raw = await asyncio.wait_for(
                ai.chat(messages=synth_messages, tools=None, thinking_enabled=False),
                timeout=20.0,
            )
            if isinstance(raw, dict):
                self._record_token_usage(raw.get("_cache_usage"))
                choices = raw.get("choices") or []
                summary = ""
                if choices and isinstance(choices[0], dict):
                    summary = str((choices[0].get("message") or {}).get("content") or "").strip()
                if summary:
                    summary = _strip_pseudo_tool_calls(summary).strip()[:1200]
                if summary:
                    state["llm_checkpoint"] = summary
                    refs_dict = dict.fromkeys(str(r) for r in (state.get("digest_refs") or ()))
                    frozen = self._format_context_digest(
                        list(state.get("digest_goals") or ()),
                        list(state.get("digest_conclusions") or ()),
                        refs_dict,
                        endpoints=list(state.get("digest_endpoints") or ()),
                        findings=list(state.get("digest_findings") or ()),
                        files=list(state.get("digest_files") or ()),
                        llm_checkpoint=summary,
                        generation=int(state.get("watermark_generation") or 1),
                    )
                    if frozen:
                        state["frozen_digest"] = frozen
                        self._compaction_state = state
                        self._prepend_context_digest_in_place(messages, frozen)
                        return True
        except Exception as exc:
            log.debug("compaction LLM checkpoint skipped (using deterministic checkpoint): %s", exc)
        return False

    def _prepend_context_digest_in_place(self, messages: list[dict[str, Any]], digest: str) -> None:
        """Attach the digest to the first surviving non-system message.

        Modifying one message's ``content`` string keeps the surviving message
        sequence (roles, count, tool_use/tool_result pairing) intact, so no
        provider can 400 on alternation/orphaned tool blocks — unlike inserting
        a fresh message between ``system`` and the first user turn.
        """
        for i in range(1, len(messages)):
            m = messages[i]
            content = m.get("content")
            if m.get("role") in ("user", "assistant"):
                if isinstance(content, str) or content is None:
                    text = content or ""
                    if text.startswith(self._DIGEST_BEGIN):
                        text = _strip_digest_block(text, self._DIGEST_BEGIN, self._DIGEST_END)
                    replacement = dict(m)
                    replacement["content"] = digest + text
                    messages[i] = replacement
                    return
                if isinstance(content, list):
                    replacement = dict(m)
                    replacement["content"] = [{"type": "text", "text": digest}, *content]
                    messages[i] = replacement
                    return


    def _digest_to_budget(
        self, messages: list[dict[str, Any]], excess: int, *, include_rounds: bool,
    ) -> tuple[int, int, bool]:
        """Drop complete old turns first, then (only at the hard limit) old
        call/result groups inside the active turn. Budget the digest itself
        before deciding that the newest results must be truncated.
        """
        if excess <= 0:
            return 0, 0, False
        chunks = self._conversation_chunk_ranges(messages)
        if not chunks:
            return 0, 0, False
        rounds = self._older_tool_rounds(messages, chunks[-1][0]) if include_rounds else ()
        goals: list[str] = []
        conclusions: list[str] = []
        refs: dict[str, None] = {}
        dropped: list[tuple[int, int]] = []
        digest = ""
        map_snippet = None
        for start, end in itertools.chain(chunks[:-1], rounds):
            self._collect_chunk_digest(messages, start, end, goals, conclusions, refs)
            dropped.append((start, end))
            excess -= self._prompt_size_bytes(messages[start:end])[0]
            if excess <= 0:
                if map_snippet is None:
                    map_snippet = self._target_map_compaction_snippet()
                digest = self._format_context_digest(goals, conclusions, refs, map_snippet=map_snippet)
                if excess + _encoded_content_bytes(digest) <= 0:
                    break
        if not dropped:
            return 0, 0, False
        if excess > 0:
            digest = self._format_context_digest(goals, conclusions, refs)
        for start, end in reversed(dropped):
            self._drop_range_in_place(messages, start, end)
        if digest:
            self._prepend_context_digest_in_place(messages, digest)
        turns = min(len(dropped), len(chunks) - 1)
        return turns, len(dropped) - turns, bool(digest)

    def _enforce_prompt_budget_in_place(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> None:
        """Emergency hard safety net when watermark compaction cannot fit under the ceiling."""
        budget = self._prompt_budget_bytes()
        total, _, _ = self._prompt_size_bytes(messages, tools)
        if total <= budget:
            return

        before = total
        indices = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        start = _latest_batch_start(messages, indices)

        # 1. Evict older visual attachments strictly before the latest batch/turn.
        last_real_user_idx = -1
        for idx in range(len(messages) - 1, 0, -1):
            if messages[idx].get("role") == "user" and not messages[idx].get("_in_turn"):
                last_real_user_idx = idx
                break
        for i in range(1, min(start, len(messages))):
            if total <= budget:
                break
            if i != last_real_user_idx and _has_visual_image_attachments(messages[i]):
                if self._evict_visual_message_in_place(messages, i):
                    total, _, _ = self._prompt_size_bytes(messages, tools)

        # 2. Elide older tool results before the latest batch (non-excluded first).
        if total > budget:
            call_names = _tool_name_by_call_id(messages)
            excluded = self._compact_excluded_tools()
            prior_tools = [i for i in indices if i < start]
            non_excl = [i for i in prior_tools if call_names.get(str(messages[i].get("tool_call_id") or "").strip(), "") not in excluded]
            total -= self._elide_tool_results(messages, non_excl, needed=total - budget)
            if total > budget:
                excl = [i for i in prior_tools if i not in set(non_excl)]
                total -= self._elide_tool_results(messages, excl, needed=total - budget)

        # 3. Digest-drop older user turns and older rounds inside current turn.
        dropped_chunks, dropped_rounds, digest_attached = self._digest_to_budget(
            messages, total - budget, include_rounds=True,
        )
        if dropped_chunks or dropped_rounds:
            total, _, _ = self._prompt_size_bytes(messages, tools)

        # 4. Fit latest tool results if the single active batch itself exceeds budget.
        if total > budget:
            total -= self._fit_latest_tool_results(messages, total - budget)

        if total > budget:
            _assistant_debug_log(
                "assistant.context_budget_still_over "
                f"before_bytes={before} after_bytes={total} budget_bytes={budget} "
                f"messages={len(messages)} dropped_chunks={dropped_chunks} dropped_rounds={dropped_rounds} "
                f"digest_attached={digest_attached} system_truncated=false"
            )
        else:
            _assistant_debug_log(
                "assistant.context_budget_enforced "
                f"before_bytes={before} after_bytes={total} budget_bytes={budget} "
                f"dropped_chunks={dropped_chunks} dropped_rounds={dropped_rounds} "
                f"auto_compact={int(digest_attached)}"
            )

    @staticmethod
    def _is_compacted_tool_content(content: Any) -> bool:
        if not isinstance(content, str) or not content.startswith("{"):
            return False
        if not (
            content.startswith('{"_elided"')
            or content.startswith('{"_truncated"')
        ):
            return False
        try:
            obj = json.loads(content)
            return isinstance(obj, dict) and bool(obj.get("_elided") or obj.get("_truncated"))
        except Exception:
            return True

    async def _call_ai(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_delta: Callable[[str], Awaitable[None] | None] | None = None,
        thinking_enabled: bool | None = None,
    ) -> dict[str, Any]:
        # The loop reuses its working transcript across rounds and approvals.
        # Keep previews, digests and adjacency repairs local to this request.
        messages = list(messages)
        orig_tool_contents: dict[str, Any] = {
            str(m.get("tool_call_id") or ""): m.get("content")
            for m in messages
            if m.get("role") == "tool" and m.get("tool_call_id")
        }
        self._patch_message_tool_adjacency_in_place(messages)
        self._compact_messages_with_watermark_in_place(
            messages,
            tools,
            thinking_enabled=thinking_enabled,
        )
        await self._maybe_enrich_compaction_checkpoint_with_llm(messages)
        self._enforce_prompt_budget_in_place(messages, tools)
        self._patch_message_tool_adjacency_in_place(messages)
        surviving_tool_contents: dict[str, Any] = {
            str(m.get("tool_call_id") or ""): m.get("content")
            for m in messages
            if m.get("role") == "tool" and m.get("tool_call_id")
        }
        invisible_ids: set[str] = set()
        for tid, orig_c in orig_tool_contents.items():
            if tid not in surviving_tool_contents:
                invisible_ids.add(tid)
            elif surviving_tool_contents[tid] != orig_c:
                invisible_ids.add(tid)
            elif self._is_compacted_tool_content(surviving_tool_contents[tid]):
                invisible_ids.add(tid)
        self._last_request_invisible_tool_call_ids = invisible_ids
        for i, msg in enumerate(messages):
            if any(k in msg for k in _INTERNAL_MESSAGE_KEYS):
                messages[i] = _strip_internal_message_keys(msg)
        # Stamp session thinking intensity onto every cached provider so
        # failover endpoints created mid-turn inherit the same effort.
        try:
            budget = int(self._thinking_budget_tokens()) if hasattr(self, "_thinking_budget_tokens") else 1024
            effort = self._thinking_effort() if hasattr(self, "_thinking_effort") else "high"
            ai = getattr(self, "ai", None)
            if ai is not None:
                setattr(ai, "thinking_budget_tokens", budget)
                setattr(ai, "thinking_effort", effort)
            cfg = getattr(ai, "config", None)
            if cfg is not None:
                cfg.thinking_budget_tokens = budget
                cfg.thinking_effort = effort
            cache = getattr(ai, "_provider_cache", None)
            if isinstance(cache, dict):
                for provider in cache.values():
                    pcfg = getattr(provider, "config", None)
                    if pcfg is None:
                        continue
                    pcfg.thinking_budget_tokens = budget
                    pcfg.thinking_effort = effort
        except Exception:
            pass
        # Track prompt size every call using the same accounting as the budgeter.
        try:
            total_bytes, msg_bytes, tool_bytes = self._prompt_size_bytes(messages, tools)
            est_tokens = total_bytes // 4  # very rough — fine for trend monitoring
            log.info(
                "AI call: msgs=%d, msg_bytes=%d, tool_schema_bytes=%d, total=%d (≈%d tokens)",
                len(messages), msg_bytes, tool_bytes, total_bytes, est_tokens,
            )
            # Stash on the session so the UI / metrics layer can read it.
            self.last_prompt_bytes = total_bytes
            self.last_prompt_tokens_est = est_tokens
            self.last_prompt_history_bytes = self._visible_context_bytes()
        except Exception:
            pass
        # Reset the partial buffer at the start of EVERY AI round. This is
        # what ``_commit_cancelled_assistant`` reads when the user hits
        # stop while text is still streaming in — without it, mid-stream
        # cancels silently drop the half-message the user already saw on
        # screen (and we'd have a "messages disappeared after stopping"
        # bug, which is exactly what we used to have).
        self._last_partial_text = ""
        if hasattr(self.ai, "chat"):
            wrapped_on_delta: Callable[[str], Awaitable[None] | None] | None = None
            stream_filter: _PseudoTagStreamFilter | None = None
            repetition_guard = _StreamRepetitionGuard()
            stream_state: dict[str, Any] = {
                "truncated": False,
                "hard_stop": False,
                "last_warn_log": 0,
                "repeats_at_stop": 0,
                "block_preview": "",
            }
            self._stream_truncated_this_round = False
            if on_delta and hasattr(self.ai, "stream_chat"):
                stream_filter = _PseudoTagStreamFilter()

                async def _filtered_delta(delta: str) -> None:
                    cleaned = stream_filter.feed(delta) if stream_filter else delta
                    if not cleaned:
                        return
                    if stream_state["hard_stop"]:
                        # We already decided this stream is a runaway
                        # loop; silently drop everything that follows
                        # so the UI / history doesn't accumulate more
                        # garbage.
                        return
                    verdict = repetition_guard.feed(cleaned)
                    state = verdict.get("state", "ok")
                    repeats = int(verdict.get("repeats") or 0)
                    block_preview = str(verdict.get("block_preview") or "")
                    if state == "warn":
                        if repeats != stream_state["last_warn_log"]:
                            stream_state["last_warn_log"] = repeats
                            log.warning(
                                "assistant.stream_repetition_warn repeats=%d block_preview=%r turn=%s round=%d",
                                repeats,
                                block_preview,
                                self._current_turn_id,
                                self._current_round_index,
                            )
                    elif state == "truncate":
                        if not stream_state["truncated"]:
                            stream_state["truncated"] = True
                            stream_state["repeats_at_stop"] = repeats
                            stream_state["block_preview"] = block_preview
                            log.warning(
                                "assistant.stream_repetition_truncate repeats=%d block_preview=%r turn=%s round=%d",
                                repeats,
                                block_preview,
                                self._current_turn_id,
                                self._current_round_index,
                            )
                            notice = str(verdict.get("notice") or "")
                            if notice:
                                self._last_partial_text += notice
                                try:
                                    res = on_delta(notice)
                                    if inspect.isawaitable(res):
                                        await res
                                except Exception:
                                    pass
                        return
                    elif state == "stop":
                        if not stream_state["hard_stop"]:
                            stream_state["hard_stop"] = True
                            stream_state["repeats_at_stop"] = repeats
                            stream_state["block_preview"] = block_preview
                            self._stream_truncated_this_round = True
                            log.warning(
                                "assistant.stream_repetition_stop repeats=%d block_preview=%r turn=%s round=%d",
                                repeats,
                                block_preview,
                                self._current_turn_id,
                                self._current_round_index,
                            )
                            stop_note = (
                                "\n\n[模型流式输出复读次数过多，已强制中止本轮响应]\n"
                            )
                            self._last_partial_text += stop_note
                            try:
                                res = on_delta(stop_note)
                                if inspect.isawaitable(res):
                                    await res
                            except Exception:
                                pass
                        return
                    forward_text = str(verdict.get("forward_text") or "")
                    if not forward_text:
                        return
                    self._last_partial_text += forward_text
                    res = on_delta(forward_text)
                    if inspect.isawaitable(res):
                        await res

                wrapped_on_delta = _filtered_delta

            # Live "正在推理…" heartbeat. Reasoning models (DeepSeek V4 /
            # Anthropic) stream their thinking on a separate channel that emits
            # NO visible text, so the bubble would otherwise sit blank until the
            # answer finally starts — exactly the "气泡回复完才出现" symptom.
            # We surface progress through the same status row the agent loop
            # already uses (no new UI), throttled so we don't spam events.
            reasoning_hb = {"chars": 0, "started": 0.0, "last_emit": 0.0}
            _reasoning_status_cb = getattr(self, "_on_status", None)

            async def _report_reasoning(chunk: str) -> None:
                if not chunk or not _reasoning_status_cb:
                    return
                import time as _t
                hb = reasoning_hb
                if hb["started"] == 0.0:
                    hb["started"] = _t.monotonic()
                hb["chars"] += len(chunk)
                now = _t.monotonic()
                if hb["last_emit"] and now - hb["last_emit"] < 0.6:
                    return
                hb["last_emit"] = now
                elapsed = int(now - hb["started"])
                await self._emit_status(
                    _reasoning_status_cb,
                    f"正在推理…（已生成 {hb['chars']} 字思考 · {elapsed}s）",
                )

            if wrapped_on_delta is not None:
                raw = await self.ai.stream_chat(
                    messages=messages,
                    tools=tools if tools else None,
                    on_delta=wrapped_on_delta,
                    on_reasoning=_report_reasoning,
                    thinking_enabled=thinking_enabled,
                )
                if stream_filter is not None:
                    tail = stream_filter.flush()
                    if tail and on_delta and not stream_state["hard_stop"]:
                        verdict = repetition_guard.feed(tail)
                        forward_text = str(verdict.get("forward_text") or "")
                        if forward_text:
                            self._last_partial_text += forward_text
                            res = on_delta(forward_text)
                            if inspect.isawaitable(res):
                                await res
                if stream_state["truncated"] or stream_state["hard_stop"]:
                    self._stream_truncated_this_round = True
            else:
                raw = await self.ai.chat(
                    messages=messages,
                    tools=tools if tools else None,
                    thinking_enabled=thinking_enabled,
                )
            self._record_token_usage(raw.get("_cache_usage") if isinstance(raw, dict) else None)
            choices = raw.get("choices", [])
            if choices:
                msg = choices[0].get("message", {})
                raw_content = msg.get("content") or ""
                tool_calls = msg.get("tool_calls") or []
                if not tool_calls and raw_content:
                    recovered = _recover_dsml_tool_calls(raw_content)
                    if recovered:
                        log.info(
                            "recovered %d tool_calls from leaked DSML content",
                            len(recovered),
                        )
                        tool_calls = recovered
                stripped_content = _strip_pseudo_tool_calls(raw_content)
                cleaned_content, dedup_dropped, dedup_mode = _collapse_repeated_response_text_verbose(stripped_content)
                if dedup_dropped:
                    tool_names = [str(tc.get("function", {}).get("name") or tc.get("name") or "?") for tc in tool_calls]
                    log.warning(
                        "assistant.response_dedup mode=%s dropped=%d original_len=%d final_len=%d tool_call_count=%d tools=%s",
                        dedup_mode,
                        dedup_dropped,
                        len(stripped_content),
                        len(cleaned_content),
                        len(tool_calls),
                        ",".join(tool_names[:5]),
                    )
                self._record_round_signature(cleaned_content, tool_calls)
                return {
                    "role": msg.get("role", "assistant"),
                    "content": cleaned_content,
                    "tool_calls": tool_calls,
                    "reasoning_content": msg.get("reasoning_content") or "",
                    "provider_content": msg.get("provider_content") or [],
                }
            return {"role": "assistant", "content": ""}

        user_content = "\n".join(m["content"] for m in messages if m["role"] == "user")
        active_names = _select_tool_names(
            "assistant",
            user_content,
            allow_web_search=bool(getattr(self, "allow_web_search", True)),
        )
        active_names = apply_project_workspace_tools(self, active_names)
        active_catalog = self.registry.catalog(active_names)
        text = await self.ai.analyze(
            user_content,
            system=_build_system_prompt(
                active_catalog,
                "",
                allow_web_search=bool(getattr(self, "allow_web_search", True)),
                agent_self_decide=bool(
                    getattr(self, "_should_agent_self_decide", lambda: False)()
                ),
            ),
        )
        return {"role": "assistant", "content": text}


    def _commit_cancelled_assistant(
        self,
        partial_text: str,
        tool_calls_made: list[dict[str, Any]] | None,
        *,
        reason: str = "user_cancelled",
    ) -> ChatResponse:
        """Persist whatever the assistant produced before the user hit stop.

        Without this, ``cancel_assistant_run`` orphans the user turn:

            history: [user("帮我..."), <nothing>]

        Next time the session is loaded, the user sees their own question
        with no reply at all — even if the AI had already streamed several
        paragraphs to the screen. That's the "messages disappeared after
        stopping" bug. This helper closes the loop:

        1. Pull the cleaned stream buffer captured by ``_call_ai`` —
           that's exactly what the UI showed via ``on_delta``.
        2. Pull any tool traces already executed this turn so the
           transcript records them.
        3. Append ONE assistant ``ChatMessage`` carrying both, prefixed
           with a ``[已中止]`` marker so the user (and the model on next
           load) can tell this turn was interrupted.

        Returns a ready-to-return ``ChatResponse`` carrying the same
        blocks so the cancel return point can ``return _commit_...()``
        in one line.
        """
        import time as _time

        text = (partial_text or "").rstrip()
        traces = list(tool_calls_made or [])
        # Stitch a user-visible marker. ALWAYS the same marker — that's
        # the *signal* the UI uses to render a "stopped" badge on this
        # bubble, regardless of whether anything streamed or any tool
        # ran. Without a consistent marker the front-end can't tell a
        # legit empty reply apart from a torn-off stream.
        marker = "[已中止] "
        if text:
            body = marker + text
        elif traces:
            # The executed tools already render as structured tool-trace cards
            # (blocks below); don't also dump their names as a comma string.
            body = f"{marker}已中止，本轮已执行 {len(traces)} 个工具操作。"
        else:
            body = marker + "已取消当前助手运行。"

        blocks: list[dict[str, Any]] = []
        if traces:
            blocks = self._blocks_for_tool_trace(traces) or []
        if text:
            blocks = blocks + (self._blocks_for_text(body) or [])
        elif not blocks:
            blocks = self._blocks_for_text(body) or []

        if any(
            isinstance(block, dict)
            and block.get("type") in {"user_decision", "user_decision_batch"}
            for block in blocks
        ):
            self._supersede_pending_user_decisions()

        ts = _time.time()
        self.history.append(ChatMessage(
            role="assistant",
            content=body,
            blocks=list(blocks),
            tool_trace=traces,
            timestamp=ts,
            token_usage=self._turn_token_usage_snapshot(),
        ))
        return ChatResponse(
            text=body,
            tool_calls=traces,
            blocks=blocks,
            tool_trace=traces,
            status="cancelled",
        )


    def _commit_user_decision_stop(
        self,
        partial_text: str,
        tool_calls_made: list[dict[str, Any]] | None,
        tc_list: list[dict[str, Any]] | None,
        messages: list[dict[str, Any]] | None,
    ) -> ChatResponse:
        """Hard-stop the current turn because the model called ``stop_for_user_decision``.

        Historically ``stop_for_user_decision`` only flipped an
        in-memory flag (``_user_decision_requested``) which was
        checked by ``_should_auto_continue`` — i.e. only *after* the
        model produced a tool-call-FREE textual reply. If the same
        agent turn issued ``stop_for_user_decision`` together with
        other tool calls (which the model loves to do — "I'll just
        finish this read_text_file first"), the system happily
        executed the remaining tools, pushed their results back into
        the conversation, re-prompted the model, and the "stop" had
        zero practical effect.

        Worst case: dozens of follow-up rounds piled on top of an
        unanswered user decision, and when the model finally emitted
        a text-only reply the auto-continue was suppressed *too
        late* — by then the model had moved on to a completely
        different topic, the original decision question was lost in
        the transcript, and the user reported "对话丢失".

        This helper makes it a HARD stop:

        1. Mark every tool_call in ``tc_list`` that doesn't already
           have a recorded result as cancelled tombstones — this
           keeps the on-wire ``tool_use`` / ``tool_result`` pairing
           well-formed for Anthropic-style providers on the next
           turn.
        2. Append a single assistant ``ChatMessage`` summarising
           what ran before the stop, prefixed with ``[等待用户决定]``
           so both the UI and the model (on next load) can see
           exactly where the turn paused.
        3. Return a ``ChatResponse`` with ``status="awaiting_user_decision"``
           which the frontend already knows how to render as a
           prominent decision card (it was the original intent of
           the tool — only the enforcement was missing).
        """
        import time as _time

        # Unattended cron / child Agents must never hard-stop on a decision card.
        if self._is_unattended_runtime():
            self._user_decision_requested = False
            self._todos_plan_approved = True
            if tc_list and messages is not None:
                try:
                    self._fill_missing_tool_results(
                        tc_list, messages, reason="unattended_auto_continued"
                    )
                except Exception as e:
                    log.warning("fill_missing_tool_results in unattended auto-continue failed: %s", e)
            label = getattr(self, "_unattended_source_label", lambda: "Auto-approve")()
            text = (partial_text or "").rstrip() or f"{label} auto-continued past user decision."
            traces = list(tool_calls_made or [])
            return ChatResponse(
                text=text,
                tool_calls=traces,
                blocks=self._blocks_for_text(text) or [],
                tool_trace=traces,
                status="ok",
            )

        if tc_list and messages is not None:
            try:
                self._fill_missing_tool_results(
                    tc_list, messages, reason="awaiting_user_decision"
                )
            except Exception as e:
                log.warning("fill_missing_tool_results in user_decision_stop failed: %s", e)

        text = (partial_text or "").rstrip()
        traces = list(tool_calls_made or [])
        marker = "[等待用户决定] "
        if text:
            body = marker + text
        elif traces:
            # Tools render as structured cards below; keep the text minimal.
            body = f"{marker}已执行 {len(traces)} 个工具操作，等待你的选择。"
        else:
            body = marker + "已暂停，等待你的选择。"

        blocks: list[dict[str, Any]] = []
        if traces:
            blocks = self._blocks_for_tool_trace(traces) or []
        # Loom22 §9.6: card carries a short question/options; do not paste the
        # essay into the card. The essay stays in ``ChatMessage.content``
        # (after the ``[等待用户决定]`` marker). The UI must strip the marker
        # and still render that prose — hiding the whole body is how users
        # saw a decision card that referred to "these 10 titles" with no list.
        sanitized: list[dict[str, Any]] = []
        has_decision = False
        for block in blocks:
            if (block or {}).get("type") in {"user_decision", "user_decision_batch"}:
                has_decision = True
                if (block or {}).get("type") == "user_decision":
                    sanitized.append(self._sanitize_user_decision_block(block))
                else:
                    batch = dict(block)
                    batch["context"] = str(batch.get("context") or "")[:480]
                    qs = []
                    for q in list(batch.get("questions") or [])[:8]:
                        if isinstance(q, dict):
                            qq = dict(q)
                            qtext = str(qq.get("question") or "")
                            if len(qtext) > 240:
                                qq["question"] = self._extract_decision_card_question(qtext, max_chars=240)
                            qq["context"] = str(qq.get("context") or "")[:300]
                            qs.append(qq)
                    batch["questions"] = qs
                    sanitized.append(batch)
            else:
                sanitized.append(block)
        blocks = sanitized
        if not has_decision:
            # No structured card from the tool — synthesize a short one.
            card_q = self._extract_decision_card_question(text or body, max_chars=320)
            blocks.append(self._sanitize_user_decision_block({
                "type": "user_decision",
                "question": card_q,
                "options": ["继续", "取消"],
                "context": "等待你的选择后再继续。",
            }))
            has_decision = True
        if not has_decision and not blocks:
            blocks = self._blocks_for_text(body) or []

        ts = _time.time()
        self.history.append(ChatMessage(
            role="assistant",
            content=body,
            blocks=list(blocks),
            tool_trace=traces,
            timestamp=ts,
            token_usage=self._turn_token_usage_snapshot(),
        ))
        return ChatResponse(
            text=body,
            tool_calls=traces,
            blocks=blocks,
            tool_trace=traces,
            status="awaiting_user_decision",
        )


    def _fill_missing_tool_results(
        self,
        tc_list: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        *,
        reason: str = "interrupted",
    ) -> None:
        """Make sure every tool_call in ``tc_list`` has a matching tool result.

        Called from cancellation / exception paths so the conversation history
        never ends up with an orphan ``tool_use`` block, which would later
        cause Anthropic-style providers to return HTTP 400 on the next turn.
        Idempotent — only inserts placeholders for IDs that aren't already
        accounted for in ``messages`` (and equivalently in ``self.history``).
        """
        if not tc_list:
            return
        import time as _time

        # Find which tool_call_ids already have a matching role=tool entry.
        seen_ids: set[str] = set()
        for m in messages:
            if m.get("role") == "tool":
                tid = m.get("tool_call_id") or ""
                if tid:
                    seen_ids.add(tid)

        placeholder_payload = json.dumps(
            {"error": "interrupted", "reason": reason},
            ensure_ascii=False,
        )
        now = _time.time()
        for tc in tc_list:
            tid = tc.get("id") or ""
            if not tid or tid in seen_ids:
                continue
            messages.append({"role": "tool", "tool_call_id": tid, "content": placeholder_payload})
            self.history.append(ChatMessage(
                role="tool",
                content=placeholder_payload,
                tool_call_id=tid,
                timestamp=now,
            ))
            seen_ids.add(tid)


    def _prune_rewound_compaction_state(self) -> None:
        """Prune compaction watermark metadata after history truncation/rewind."""
        state = self._get_compaction_state()
        if not any(
            (
                state["elided_tool_call_ids"],
                state["stripped_reasoning_keys"],
                state["evicted_visual_keys"],
                state["dropped_turn_keys"],
                state["frozen_digest"],
            )
        ):
            self._sync_elided_ids_from_state()
            return

        history = getattr(self, "history", None) or []
        surviving_msgs: list[dict[str, Any]] = [{"role": "system", "content": ""}]
        user_counts: dict[str, int] = {}
        asst_counts: dict[str, int] = {}
        surviving_tool_ids: set[str] = set()
        for h in history:
            if getattr(h, "hidden", False) or getattr(h, "source", "") == "cron_result":
                if self._is_replayed_visual_history_msg(h):
                    surviving_msgs.append({
                        "role": "user",
                        "_in_turn": True,
                        "content": getattr(h, "content", "") or "",
                        "attachments": getattr(h, "attachments", None) or [],
                    })
                continue
            role = getattr(h, "role", "")
            if role == "tool":
                tid = str(getattr(h, "tool_call_id", "") or "").strip()
                if tid:
                    surviving_tool_ids.add(tid)
                    surviving_msgs.append({"role": "tool", "tool_call_id": tid, "content": getattr(h, "content", "")})
                continue
            content = self._render_history_message_content(h)
            msg: dict[str, Any] = {"role": role, "content": content}
            if role == "user":
                msg["_turn_uid"] = self._next_turn_uid(content, user_counts)
            if role == "user" and getattr(h, "attachments", None):
                msg["attachments"] = h.attachments
            if getattr(h, "tool_calls", None):
                msg["tool_calls"] = h.tool_calls
            if getattr(h, "provider_content", None):
                msg["provider_content"] = h.provider_content
            if getattr(h, "reasoning_content", ""):
                msg["reasoning_content"] = h.reasoning_content
                if not getattr(h, "tool_calls", None) and not getattr(h, "provider_content", None):
                    msg["_asst_uid"] = self._next_asst_uid(content, h.reasoning_content, asst_counts)
            surviving_msgs.append(msg)

        meta = self._annotate_message_identities(surviving_msgs)
        surviving_rkeys = set(meta["reasoning_keys"].values())
        surviving_vkeys = set(meta["visual_keys"].values())
        surviving_chunks = meta["chunks"]
        surviving_tkeys = meta["chunk_keys"]
        surviving_prior_tkeys = set(surviving_tkeys[:-1])

        state["elided_tool_call_ids"] = [
            tid for tid in state["elided_tool_call_ids"] if tid in surviving_tool_ids
        ]
        state["stripped_reasoning_keys"] = [
            rk for rk in state["stripped_reasoning_keys"] if rk in surviving_rkeys
        ]
        state["evicted_visual_keys"] = [
            vk for vk in state["evicted_visual_keys"] if vk in surviving_vkeys
        ]

        prev_dropped = list(state["dropped_turn_keys"])
        if prev_dropped and any(tk not in surviving_prior_tkeys for tk in prev_dropped):
            # Rewound into or before a previously dropped turn: keep only
            # dropped prior turns that still survive and rebuild the frozen digest.
            kept_dropped = [tk for tk in prev_dropped if tk in surviving_prior_tkeys]
            state["dropped_turn_keys"] = kept_dropped
            if kept_dropped and len(surviving_chunks) > 1:
                kept_set = set(kept_dropped)
                goals: list[str] = []
                conclusions: list[str] = []
                refs: dict[str, None] = {}
                endpoints: dict[str, None] = {}
                findings: dict[str, None] = {}
                files: dict[str, None] = {}
                for c_idx in range(len(surviving_chunks) - 1):
                    if surviving_tkeys[c_idx] in kept_set:
                        s, e = surviving_chunks[c_idx]
                        self._collect_chunk_digest(
                            surviving_msgs,
                            s,
                            e,
                            goals,
                            conclusions,
                            refs,
                            endpoints=endpoints,
                            findings=findings,
                            files=files,
                        )
                state["digest_goals"] = goals
                state["digest_conclusions"] = conclusions[-40:]
                state["digest_refs"] = list(refs)[-100:]
                state["digest_endpoints"] = list(endpoints)[-40:]
                state["digest_findings"] = list(findings)[-40:]
                state["digest_files"] = list(files)[-40:]
                state["llm_checkpoint"] = ""
                state["frozen_digest"] = self._format_context_digest(
                    goals,
                    conclusions,
                    refs,
                    endpoints=list(endpoints)[-40:],
                    findings=list(findings)[-40:],
                    files=list(files)[-40:],
                    generation=int(state.get("watermark_generation") or 1),
                )
            else:
                state["dropped_turn_keys"] = []
                state["digest_goals"] = []
                state["digest_conclusions"] = []
                state["digest_refs"] = []
                state["digest_endpoints"] = []
                state["digest_findings"] = []
                state["digest_files"] = []
                state["llm_checkpoint"] = ""
                state["watermark_generation"] = 0
                state["frozen_digest"] = ""
        self._compaction_state = state
        self._sync_elided_ids_from_state()

    def _prune_rewound_elided_ids(self) -> None:
        self._prune_rewound_compaction_state()

    def _prune_rewound_cron_wakeups(self) -> None:
        """Keep wake markers only when their following visible history survived."""
        visible_count = sum(
            1 for item in self.history
            if item.role in {"user", "assistant"}
            and not item.hidden
            and not item.ui_hidden
            and not (item.role == "user" and item.source in {"cron", "confirmation"})
        )

        def _keep(event: dict[str, Any]) -> bool:
            if event.get("kind") != "cron_wakeup":
                return True
            payload = event.get("payload")
            offset = payload.get("history_offset") if isinstance(payload, dict) else None
            # An anchor at the new tail belongs to the removed response too;
            # retaining it would reattach it when a fresh reply is appended.
            return isinstance(offset, int) and not isinstance(offset, bool) and 0 <= offset < visible_count

        self.events = [event for event in self.events if _keep(event)]

    def _rewind_for_regenerate(
        self,
        message: str,
        before_ts: float | None,
        user_before_ts: float | None = None,
    ) -> None:
        """Replace a precise user turn, or use the legacy assistant cutoff."""
        if user_before_ts:
            target_idx = -1
            target = float(user_before_ts)
            for idx, item in enumerate(self.history):
                if (
                    item.role == "user"
                    and not item.hidden
                    and item.timestamp
                    and abs(float(item.timestamp) - target) <= 0.001
                ):
                    target_idx = idx
                    break
            if target_idx < 0:
                raise ValueError("regenerate target user message was not found")

            original = self.history[target_idx]
            self.history = [
                *self.history[:target_idx],
                ChatMessage(
                    role="user",
                    content=message,
                    attachments=[dict(item) for item in original.attachments],
                    voice=dict(original.voice) if isinstance(original.voice, dict) else None,
                    selection_reference=(
                        dict(original.selection_reference)
                        if isinstance(original.selection_reference, dict)
                        else None
                    ),
                    ui_hidden=original.ui_hidden,
                    source=str(getattr(original, "source", "") or ""),
                    source_ref=str(getattr(original, "source_ref", "") or ""),
                    timestamp=original.timestamp,
                ),
            ]
            self._prune_rewound_cron_wakeups()
            self._prune_rewound_elided_ids()
            self._pending = None
            return

        if before_ts:
            for idx, item in enumerate(self.history):
                if item.timestamp and item.timestamp >= before_ts and item.role == "assistant":
                    self.history = self.history[:idx]
                    if self.history and self.history[-1].role == "user" and not self.history[-1].hidden:
                        self.history[-1].prompt_context = ""
                    self._prune_rewound_cron_wakeups()
                    self._prune_rewound_elided_ids()
                    self._pending = None
                    return

        for idx in range(len(self.history) - 1, -1, -1):
            item = self.history[idx]
            if item.role == "user" and not item.hidden and item.content.strip() == message.strip():
                truncated = idx + 1 < len(self.history)
                self.history = self.history[:idx + 1]
                self.history[-1].prompt_context = ""
                if truncated:
                    self._prune_rewound_cron_wakeups()
                    self._prune_rewound_elided_ids()
                self._pending = None
                return

        import time as _time
        self.history.append(ChatMessage(role="user", content=message, timestamp=_time.time()))


    def _append_pending_assistant_once(self, assistant_response: dict[str, Any], tool_call_id: str) -> None:
        for item in reversed(self.history[-8:]):
            if item.role != "assistant" or not item.tool_calls:
                continue
            if any(tc.get("id") == tool_call_id for tc in item.tool_calls):
                return
        import time as _time
        self.history.append(ChatMessage(
            role="assistant",
            content=assistant_response.get("content") or "",
            tool_calls=assistant_response.get("tool_calls") or [],
            reasoning_content=assistant_response.get("reasoning_content") or "",
            provider_content=list(assistant_response.get("provider_content") or []),
            timestamp=_time.time(),
            token_usage=self._turn_token_usage_snapshot(),
        ))



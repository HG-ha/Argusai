"""AssistantSession method mixin split from session.py."""

from __future__ import annotations

import inspect
import itertools
import json
import logging
import re
import time
from typing import Any, Iterable

from .attachments import *
from .messages import *
from .output import *
from .skills import *
from .streaming import *
from .tools import *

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
    else:
        content = getattr(message, "content", None)
        tool_calls = getattr(message, "tool_calls", None)
        reasoning = getattr(message, "reasoning_content", None)
    return _utf8_size(content) + _utf8_size(reasoning) + _utf8_size(tool_calls)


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
        try:
            obj = json.loads(content)
        except Exception:
            return hint
        if isinstance(obj, dict):
            cap = self._tool_result_summary_cap()
            for k in (
                "ok", "case_id", "artifact_ref", "evidence_ref", "interaction_ref",
                "error", "status", "count", "total", "id", "name", "url", "target_url",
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


    def _compact_old_tool_results_in_place(self, messages: list[dict[str, Any]]) -> int:
        """Elide old results outside the keep-last window and the latest batch.
        Returns the number of request bytes saved.

        Replaces dicts at the list slot rather than mutating in-place,
        so callers that did ``list(messages)`` see their copy untouched
        but the underlying tool dict is preserved (no aliasing surprises
        on the assistant.tool_calls / tool.tool_call_id pairing).

        Gated behind actual byte pressure (``trigger_bytes``, well below the
        proactive digest-drop / hard-enforce stages that run right after this
        one): eliding purely because the tool-result COUNT crossed
        ``keep_last`` — regardless of whether the prompt is anywhere near
        budget — rewrites an old message's content on almost every
        tool-heavy turn. That busts the provider's byte-exact prompt-cache
        prefix from that position onward for the *whole* request, far more
        often than the elision ever saves meaningful tokens (DeepSeek's
        cache-hit rate is ~12x cheaper than miss, so a stable larger prefix
        usually beats a smaller but constantly-changing one).
        """
        # Collect indices of all ``tool``-role messages in order.
        tool_idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        keep_last = self._tool_result_keep_last()
        if keep_last == 0:
            return 0
        if len(tool_idx) <= keep_last:
            return 0
        trigger_bytes = int(self._context_window_tokens() * 0.45 * 4)
        total, _, _ = self._prompt_size_bytes(messages)
        if total <= trigger_bytes:
            return 0
        start = _latest_batch_start(messages, tool_idx)
        saved = self._elide_tool_results(messages, (i for i in tool_idx[:-keep_last] if i < start))
        if saved:
            log.info("AI call: compacted old tool results, saved %d bytes", saved)
        return saved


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
            try:
                msg_bytes += len(json.dumps(m, ensure_ascii=False, default=str).encode("utf-8", errors="ignore"))
            except Exception:
                content = m.get("content")
                if isinstance(content, str):
                    msg_bytes += len(content.encode("utf-8", errors="ignore"))
        if tools:
            try:
                tool_bytes = len(json.dumps(tools, ensure_ascii=False, default=str).encode("utf-8", errors="ignore"))
            except Exception:
                tool_bytes = 0
        return msg_bytes + tool_bytes, msg_bytes, tool_bytes


    @classmethod
    def _native_context_window(cls, endpoints: Iterable[Any], selection: dict[str, str] | None) -> int:
        """Resolve a live or stored conversation's model without selecting a new one."""
        from argusai.core.ai_model_limits import resolve_endpoint_model_limits

        enabled = [ep for ep in endpoints if getattr(ep, "enabled", True)]
        if not enabled:
            return 0
        if selection and selection.get("endpoint_key") and selection.get("model"):
            for ep in enabled:
                if cls.native_endpoint_key(ep) == selection["endpoint_key"]:
                    return resolve_endpoint_model_limits(ep, selection["model"])[0]
            return 0
        primary = max(enabled, key=lambda ep: int(getattr(ep, "priority", 0) or 0))
        return resolve_endpoint_model_limits(primary)[0]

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


    def _prompt_budget_bytes(self) -> int:
        # Keep the same policy as the settings recommendation UI: only use
        # ~70% of the model window for input, leaving room for output and
        # provider-specific accounting differences. Token estimate is rough,
        # but good enough as a final preflight guard.
        return max(4096, int(self._context_window_tokens() * 0.70 * 4))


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
        for i in range(start, len(messages) - 1):
            if messages[i].get("role") != "assistant" or messages[i + 1].get("role") != "tool":
                continue
            if previous is not None:
                yield previous
            end = i + 2
            while end < len(messages) and messages[end].get("role") == "tool":
                end += 1
            previous = (i, end)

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
    _DIGEST_BEGIN = "[早期对话已压缩为摘要（完整记录在会话历史中，可用 search_memory / artifact_read 找回）]"
    _DIGEST_END = "[摘要结束]"

    def _collect_chunk_digest(
        self,
        messages: list[dict[str, Any]],
        start: int,
        end: int,
        goals: list[str],
        conclusions: list[str],
        refs: dict[str, None],
    ) -> None:
        """Pull the task-critical gist out of one dropped user-turn chunk."""
        for m in messages[start:end]:
            role = m.get("role")
            content = m.get("content")
            text = content.strip() if isinstance(content, str) else ""
            if role == "user":
                # Skip our own injected continuation/budget nudges and an
                # already-prepended digest — they carry no original intent.
                if text and not m.get("_in_turn") and not text.startswith(self._DIGEST_BEGIN):
                    try:
                        from .engagement import is_greenlight_seed_text

                        if is_greenlight_seed_text(text):
                            continue
                    except Exception:
                        pass
                    goals.append(text[:200])
            elif role == "assistant":
                if text:
                    conclusions.append(text[:160])
            elif role == "tool" and text:
                payload = text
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

    def _format_context_digest(
        self,
        goals: list[str],
        conclusions: list[str],
        refs: dict[str, None],
        *,
        cap: int = 3500,
        map_snippet: str | None = None,
    ) -> str:
        if map_snippet is None:
            map_snippet = self._target_map_compaction_snippet()
        if not (goals or conclusions or refs or map_snippet):
            return ""
        lines = [self._DIGEST_BEGIN]
        if goals:
            lines.append("目标:")
            lines.extend(f"- {g}" for g in goals)
        if map_snippet:
            lines.append("目标资产与关系图:")
            lines.append(map_snippet)
        if conclusions:
            lines.append("进展/结论:")
            lines.extend(f"- {c}" for c in conclusions[-6:])
        if refs:
            lines.append("关键产物:")
            lines.extend(f"- {r}" for r in list(refs)[:20])
        lines.append(self._DIGEST_END)
        block = "\n".join(lines)
        if len(block) > cap:
            block = block[: cap - len(self._DIGEST_END) - 4] + "…\n" + self._DIGEST_END
        return block + "\n\n"

    def _prepend_context_digest_in_place(self, messages: list[dict[str, Any]], digest: str) -> None:
        """Attach the digest to the first surviving non-system message.

        Modifying one message's ``content`` string keeps the surviving message
        sequence (roles, count, tool_use/tool_result pairing) intact, so no
        provider can 400 on alternation/orphaned tool blocks — unlike inserting
        a fresh message between ``system`` and the first user turn.
        """
        for i in range(1, len(messages)):
            m = messages[i]
            if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str):
                replacement = dict(m)
                replacement["content"] = digest + (m.get("content") or "")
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

    def _proactive_auto_compact_in_place(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> None:
        """Loom22 §12.6 — digest-drop old chunks before the hard budget wall.

        Triggered when estimated prompt size exceeds ``auto_compact_ratio`` of
        the full context window (not the 70% hard budget). ``0`` disables.
        Never rewrites the stable system/kernel prefix.
        """
        ratio = 0.8
        try:
            if hasattr(self, "_auto_compact_ratio"):
                ratio = float(self._auto_compact_ratio())
        except Exception:
            ratio = 0.8
        if ratio <= 0:
            return
        soft_budget = max(4096, int(self._context_window_tokens() * ratio * 4))
        total, _, _ = self._prompt_size_bytes(messages, tools)
        if total <= soft_budget:
            return

        before = total
        dropped, _, _ = self._digest_to_budget(messages, total - soft_budget, include_rounds=False)
        if dropped:
            total, _, _ = self._prompt_size_bytes(messages, tools)
            _assistant_debug_log(
                f"[agent-debug] event=auto_compact before_bytes={before} after_bytes={total} "
                f"soft_budget={soft_budget} dropped_chunks={dropped} ratio={ratio}"
            )


    def _enforce_prompt_budget_in_place(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> None:
        budget = self._prompt_budget_bytes()
        total, _, _ = self._prompt_size_bytes(messages, tools)
        if total <= budget:
            return

        before = total
        # A single byte over budget used to erase every observation, including
        # the results the model has never seen. Spend older results first.
        indices = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
        start = _latest_batch_start(messages, indices)
        total -= self._elide_tool_results(messages, (i for i in indices if i < start), needed=total - budget)

        dropped_chunks, dropped_rounds, digest_attached = self._digest_to_budget(
            messages, total - budget, include_rounds=True,
        )
        if dropped_chunks or dropped_rounds:
            total, _, _ = self._prompt_size_bytes(messages, tools)

        if total > budget:
            total -= self._fit_latest_tool_results(messages, total - budget)

        # Loom22 §12.5: never truncate the stable system/kernel prefix. If still
        # over budget after digest-drop of old conversation chunks, keep the
        # oversize prompt and log — rewriting messages[0] would bust provider
        # prompt caches every turn.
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
        self._patch_message_tool_adjacency_in_place(messages)
        self._compact_old_tool_results_in_place(messages)
        self._proactive_auto_compact_in_place(messages, tools)
        self._enforce_prompt_budget_in_place(messages, tools)
        self._patch_message_tool_adjacency_in_place(messages)
        for i, msg in enumerate(messages):
            if "_in_turn" in msg:
                messages[i] = dict(msg)
                del messages[i]["_in_turn"]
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
        # Track prompt size every call. The model's prefill cost is roughly
        # linear in input bytes, so a single 500 KB request will dominate
        # the user-visible latency. Logging this lets us correlate "AI feels
        # slow" with "we sent it 380 KB".
        try:
            msg_bytes = 0
            tool_bytes = 0
            for m in messages:
                c = m.get("content")
                if isinstance(c, str):
                    msg_bytes += len(c.encode("utf-8", errors="ignore"))
                # Also account for tool_calls payloads on assistant turns.
                tc_list = m.get("tool_calls")
                if isinstance(tc_list, list):
                    try:
                        msg_bytes += len(json.dumps(tc_list, ensure_ascii=False, default=str).encode("utf-8", errors="ignore"))
                    except Exception:
                        pass
            if tools:
                try:
                    tool_bytes = len(json.dumps(tools, ensure_ascii=False, default=str).encode("utf-8", errors="ignore"))
                except Exception:
                    tool_bytes = 0
            total_bytes = msg_bytes + tool_bytes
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
            self._pending = None
            return

        if before_ts:
            for idx, item in enumerate(self.history):
                if item.timestamp and item.timestamp >= before_ts and item.role == "assistant":
                    self.history = self.history[:idx]
                    self._prune_rewound_cron_wakeups()
                    self._pending = None
                    return

        for idx in range(len(self.history) - 1, -1, -1):
            item = self.history[idx]
            if item.role == "user" and not item.hidden and item.content.strip() == message.strip():
                truncated = idx + 1 < len(self.history)
                self.history = self.history[:idx + 1]
                if truncated:
                    self._prune_rewound_cron_wakeups()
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



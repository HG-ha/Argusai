"""Cache-friendly unified watermark compaction regression suite.

Covers:
1. Long-session (>=150 requests) prefix-cache stability — prefix changes ONLY
   at infrequent compaction events, and stays byte-identical between events.
2. Below-R verbatim preservation (prior reasoning, screenshots, tool results),
   followed by unified single-event reduction at R down toward T = R * 0.60,
   including frozen digest across subsequent target-map mutations.
3. DeepSeek current-turn constraint — reasoning_content after the last real
   (non-_in_turn) user turn is never stripped even when the single turn exceeds R.
4. Settings defaults/clamping/disable (0), UI/i18n contract & save_settings
   round-trip, hard ceiling alignment with endpoint max_tokens, and
   ``assistant_tool_result_keep_last`` enforcement.
5. Session persistence (to_dict/from_dict, legacy elided_tool_call_ids load,
   MAX_HISTORY sliding resilience, _rewind_for_regenerate, save_assistant_context).
"""

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from argusai.core.ai import AIEndpoint
from argusai.core.assistant.messages import ChatMessage
from argusai.core.assistant.session import AssistantSession
from argusai.core.assistant.session_budget import _COMPACT_TARGET_FACTOR
from argusai.core.assistant.tools import ToolRegistry
from argusai.core.settings import (
    DEFAULT_AUTO_COMPACT_RATIO,
    SettingsManager,
    normalize_auto_compact_ratio,
)
from argusai.gui.assistant_sessions import AssistantSessionsMixin
from argusai.gui.settings import SettingsMixin


def _make_api(tmp_path: Path, **assistant_overrides):
    mgr = SettingsManager(tmp_path / "settings.json")
    s = mgr.get()
    for k, v in assistant_overrides.items():
        setattr(s, k, v)
    mgr.save(s)
    return SimpleNamespace(settings_mgr=mgr)


def test_long_session_prefix_changes_only_at_compaction_events_over_150_requests() -> None:
    """Over >=150 requests across many turns with reasoning, tool outputs and
    screenshots, the sent prompt prefix before the newly appended items must
    stay 100% byte-identical between compaction events."""

    sent_history: list[list[dict]] = []

    class CaptureAI:
        async def chat(self, messages=None, tools=None, thinking_enabled=None):  # noqa: ANN001
            sent_history.append([json.loads(json.dumps(m, ensure_ascii=False)) for m in (messages or [])])
            return {"choices": [{"message": {"content": "ok", "tool_calls": []}}]}

    session = AssistantSession(ai_provider=CaptureAI())
    # 32K context window -> R (0.60) = 78,643 bytes; T (0.36) = 47,185 bytes.
    session._context_window_tokens = lambda: 32768  # type: ignore[method-assign]
    session._tool_result_keep_last = lambda: 2  # type: ignore[method-assign]

    transcript: list[dict] = [{"role": "system", "content": "SYSTEM PROMPT BASE"}]
    event_indices: list[int] = []

    req_idx = 0
    for turn in range(40):
        transcript.append({"role": "user", "content": f"User turn {turn}: audit endpoint /api/v{turn}"})
        for step in range(4):
            tc_id = f"tc_{turn}_{step}"
            transcript.append({
                "role": "assistant",
                "content": "",
                "reasoning_content": f"Turn {turn} step {step} reasoning: " + ("r" * 450),
                "tool_calls": [{"id": tc_id, "type": "function", "function": {"name": "grep_text", "arguments": "{}"}}],
            })
            transcript.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "content": json.dumps({
                    "ok": True,
                    "artifact_ref": f"art-{turn}-{step}",
                    "data": ("d" * 700),
                }),
            })
            if step == 1:
                transcript.append({
                    "role": "user",
                    "_in_turn": True,
                    "content": f"Visual attachment(s) captured by YOUR OWN tool call `browser_screenshot` in this turn: s_{turn}.png",
                    "attachments": [{
                        "type": "image",
                        "mime": "image/jpeg",
                        "name": f"s_{turn}.png",
                        "path": f"shots/s_{turn}.png",
                        "data_base64": "B" * 200,
                    }],
                })
            prev_state = json.dumps(session._serialize_compaction_state(), sort_keys=True)
            asyncio.run(session._call_ai(transcript, []))
            new_state = json.dumps(session._serialize_compaction_state(), sort_keys=True)
            if new_state != prev_state:
                event_indices.append(req_idx)
            req_idx += 1

    assert len(sent_history) == 160
    assert 2 <= len(event_indices) <= 12, f"expected few batched compaction events, got {event_indices}"

    # Check consecutive requests: between compaction events, the entire previous
    # sent transcript is an exact byte-for-byte prefix of the next request!
    event_set = set(event_indices)
    for idx in range(1, len(sent_history)):
        if idx in event_set:
            continue
        prev_sent = sent_history[idx - 1]
        cur_sent = sent_history[idx]
        assert len(cur_sent) >= len(prev_sent), f"req {idx} shrank outside compaction event"
        assert cur_sent[: len(prev_sent)] == prev_sent, f"prefix cache miss at non-compaction req {idx}"


def test_below_R_preserves_everything_and_compaction_freezes_target_map_digest(tmp_path: Path) -> None:
    """Below R, prior reasoning, images, and tool results remain verbatim.
    When R is exceeded, one compaction event strips old reasoning, elides old tool
    results (preserving target_map_get), evicts old images, and freezes the
    digest verbatim even when target map state later changes."""

    from argusai.core.tools.case_mcp import _resolve_case_store

    api = _make_api(tmp_path)
    store = _resolve_case_store(api)
    created = store.create_case(title="Demo Target Case", target={"type": "url", "value": "https://app.example"})
    cid = created["id"]
    store.upsert_target_map(
        cid,
        nodes=[{"id": "n1", "kind": "endpoint", "value": "/api/INITIAL_NODE_ALPHA", "label": "INITIAL_NODE_ALPHA"}],
    )

    provider = SimpleNamespace(chat=AsyncMock(return_value={"choices": []}))
    reg = ToolRegistry(api=api)
    session = AssistantSession(registry=reg, ai_provider=provider)
    session.current_case_id = cid
    session._context_window_tokens = lambda: 8192  # R = 19,660 bytes; T = 11,796 bytes
    session._tool_result_keep_last = lambda: 1  # type: ignore[method-assign]

    # Step 1: Turn 0 + Turn 1 below R (~12 KB < 19.6 KB) -> nothing stripped/elided/evicted.
    msgs: list[dict] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "Turn 0 initial goal: " + ("p" * 2000)},
        {
            "role": "assistant",
            "content": "Turn 0 progress: " + ("q" * 2000),
            "reasoning_content": "turn0 reasoning " * 15,
            "tool_calls": [{"id": "t0", "type": "function", "function": {"name": "grep_text", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "t0", "content": json.dumps({"ok": True, "artifact_ref": "art-0", "data": "d" * 600})},
        {
            "role": "user",
            "_in_turn": True,
            "content": "Visual attachment(s) captured by YOUR OWN tool call `browser_screenshot`: shot0.png",
            "attachments": [{"type": "image", "mime": "image/jpeg", "name": "shot0.png", "path": "shots/shot0.png", "data_base64": "A" * 200}],
        },
        {"role": "user", "content": "Turn 1 middle investigation"},
    ]
    asyncio.run(session._call_ai(msgs, []))
    below = provider.chat.await_args.kwargs["messages"]
    assert below[2]["reasoning_content"].startswith("turn0 reasoning")
    assert '"data":' in below[3]["content"]
    assert below[4]["attachments"][0]["name"] == "shot0.png"
    assert session._DIGEST_BEGIN not in below[1]["content"]

    # Step 2: Add Turn 1 heavy body + Turn 2 so prompt crosses R (19.6 KB), Phase 1
    # leaves > T (11.8 KB) due to Turn 0/1/2 prose, and Phase 2 drops Turn 0.
    msgs.extend([
        {
            "role": "assistant",
            "content": "Turn 1 reply: " + ("u" * 6000),
            "reasoning_content": "turn1 reasoning " * 400,
            "tool_calls": [
                {"id": "tm1", "type": "function", "function": {"name": "target_map_get", "arguments": "{}"}},
                {"id": "t1", "type": "function", "function": {"name": "grep_text", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "tm1", "content": json.dumps({"ok": True, "map_version": "v1"})},
        {"role": "tool", "tool_call_id": "t1", "content": json.dumps({"ok": True, "data": "e" * 7000})},
        {
            "role": "user",
            "_in_turn": True,
            "content": "Visual attachment(s) captured by YOUR OWN tool call `browser_screenshot`: shot1.png",
            "attachments": [{"type": "image", "mime": "image/jpeg", "name": "shot1.png", "path": "shots/shot1.png", "data_base64": "C" * 200}],
        },
        {"role": "user", "content": "Turn 2 current work: " + ("w" * 3500)},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "current turn2 reasoning MUST STAY",
            "tool_calls": [{"id": "t2", "type": "function", "function": {"name": "read_text_file", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "t2", "content": json.dumps({"ok": True, "content": "latest tool output"})},
    ])
    asyncio.run(session._call_ai(msgs, []))
    sent_after_compact = provider.chat.await_args.kwargs["messages"]
    blob_compact = "\n".join(str(m.get("content") or "") for m in sent_after_compact)
    assert session._DIGEST_BEGIN in sent_after_compact[1]["content"]
    assert "Turn 0 initial goal" in sent_after_compact[1]["content"]
    assert "INITIAL_NODE_ALPHA" in sent_after_compact[1]["content"]
    assert "shot1.png" in blob_compact and "removed from context" in blob_compact
    assert "vision_inspect_image" in blob_compact
    # Turn 1 survives with target_map_get intact, t1 elided, reasoning stripped, shot1 evicted; Turn 2 reasoning preserved!
    tm1_tool = next(m for m in sent_after_compact if m.get("tool_call_id") == "tm1")
    assert '"map_version": "v1"' in tm1_tool["content"]
    t1_asst = next(m for m in sent_after_compact if m.get("role") == "assistant" and "Turn 1 reply" in (m.get("content") or ""))
    assert "reasoning_content" not in t1_asst
    t1_tool = next(m for m in sent_after_compact if m.get("tool_call_id") == "t1")
    assert json.loads(t1_tool["content"])["_elided"] is True
    assert sent_after_compact[-2]["reasoning_content"] == "current turn2 reasoning MUST STAY"
    frozen_before_map_change = sent_after_compact[1]["content"]

    # Step 3: Mutate the case's target map, add a tiny current-turn step (still < R),
    # and verify the frozen digest is byte-identical (NOT regenerated from new target map!).
    store.upsert_target_map(
        cid,
        nodes=[{"id": "n2", "kind": "endpoint", "value": "/api/MUTATED_NODE_BETA", "label": "MUTATED_NODE_BETA"}],
    )
    msgs.extend([
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "current turn2 next reasoning",
            "tool_calls": [{"id": "t3", "type": "function", "function": {"name": "read_text_file", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "t3", "content": json.dumps({"ok": True, "content": "small follow-up"})},
    ])
    asyncio.run(session._call_ai(msgs, []))
    sent_next = provider.chat.await_args.kwargs["messages"]
    assert sent_next[1]["content"] == frozen_before_map_change
    assert "MUTATED_NODE_BETA" not in sent_next[1]["content"]
    assert sent_next[:-2] == sent_after_compact


def test_deepseek_current_turn_reasoning_never_stripped_when_single_turn_exceeds_R() -> None:
    """When one huge turn exceeds R, watermark moves into the turn only for
    tool-result elision and visual notes — never stripping current-turn reasoning."""

    provider = SimpleNamespace(chat=AsyncMock(return_value={"choices": []}))
    session = AssistantSession(ai_provider=provider)
    session._context_window_tokens = lambda: 8192  # R = 19,660 bytes; T = 11,796 bytes; hard = 22,937
    session._tool_result_keep_last = lambda: 1  # type: ignore[method-assign]

    msgs: list[dict] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "single long turn"},
    ]
    for i in range(4):
        msgs.append({
            "role": "assistant",
            "content": "",
            "reasoning_content": f"round {i} deepseek thought",
            "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "browser_screenshot", "arguments": "{}"}}],
        })
        msgs.append({
            "role": "tool",
            "tool_call_id": f"c{i}",
            "content": json.dumps({"ok": True, "data": "z" * 1800}),
        })
        msgs.append({
            "role": "user",
            "_in_turn": True,
            "content": f"Visual attachment(s) captured by YOUR OWN tool call `browser_screenshot`: r{i}.png",
            "attachments": [{"type": "image", "mime": "image/jpeg", "name": f"r{i}.png", "path": f"shots/r{i}.png", "data_base64": "X" * 200}],
        })

    asyncio.run(session._call_ai(msgs, []))
    sent = provider.chat.await_args.kwargs["messages"]
    # Every assistant message after the real user message kept its reasoning_content!
    assert [m.get("reasoning_content") for m in sent if m.get("role") == "assistant"] == [
        f"round {i} deepseek thought" for i in range(4)
    ]
    # Earlier tool results/images compacted while latest rounds stayed intact.
    assert json.loads(next(m for m in sent if m.get("tool_call_id") == "c0")["content"])["_elided"] is True
    assert not json.loads(next(m for m in sent if m.get("tool_call_id") == "c3")["content"]).get("_elided")
    attached = [m for m in sent if m.get("attachments")]
    assert len(attached) == 2
    assert [m["attachments"][0]["name"] for m in attached] == ["r2.png", "r3.png"]


def test_settings_ratio_default_clamp_disable_roundtrip_and_keep_last(tmp_path: Path) -> None:
    """Verify auto_compact_ratio default 0.60, clamping, 0=disable, settings
    round-trip via SettingsMixin, hard ceiling consistency, and keep_last."""

    mgr = SettingsManager(tmp_path / "settings.json")
    s = mgr.get()
    assert s.assistant_auto_compact_ratio == DEFAULT_AUTO_COMPACT_RATIO == 0.60
    assert _COMPACT_TARGET_FACTOR == 0.60

    assert normalize_auto_compact_ratio(None) == 0.60
    assert normalize_auto_compact_ratio("") == 0.60
    assert normalize_auto_compact_ratio("invalid") == 0.60
    assert normalize_auto_compact_ratio(0) == 0.0
    assert normalize_auto_compact_ratio(-0.5) == 0.0
    assert normalize_auto_compact_ratio(0.10) == 0.30
    assert normalize_auto_compact_ratio(1.20) == 0.95
    assert normalize_auto_compact_ratio(0.75) == 0.75

    class _SettingsApi(SettingsMixin):
        def __init__(self, settings_mgr: SettingsManager) -> None:
            self.settings_mgr = settings_mgr

        @staticmethod
        def _channels_runtime():
            return type("Runtime", (), {"refresh": lambda self: None})()

    api = _SettingsApi(mgr)
    assert api.get_settings()["assistant"]["auto_compact_ratio"] == 0.60
    assert api.save_settings({"assistant": {"auto_compact_ratio": 0.45, "tool_result_keep_last": 5}})["ok"] is True
    assert SettingsManager(mgr.path).load().assistant_auto_compact_ratio == 0.45
    assert SettingsManager(mgr.path).load().assistant_tool_result_keep_last == 5

    session = AssistantSession(registry=ToolRegistry(api=api))
    assert session._auto_compact_ratio() == 0.45
    assert session._tool_result_keep_last() == 5

    # When configured <= 0, _tool_result_keep_last falls back to derived window policy.
    api.save_settings({"assistant": {"tool_result_keep_last": 0}})
    session._context_window_tokens = lambda: 32 * 1024  # type: ignore[method-assign]
    assert session._tool_result_keep_last() == 6

    # Hard ceiling >= R and capped below window - max_output_tokens when matched.
    ep = AIEndpoint(name="p", context_window=32768, max_tokens=16384, model="m")
    session_ep = AssistantSession(
        registry=ToolRegistry(api=_make_api(tmp_path, assistant_auto_compact_ratio=0.80)),
        ai_provider=SimpleNamespace(config=SimpleNamespace(context_window=32768, max_tokens=8192)),
    )
    session_ep.registry.api.settings_mgr.get().ai_endpoints = [ep]
    # ep max_tokens=16384 vs 32768 window -> hard_ratio=0.90 (29491 tok), capped by 32768-16384=16384 tok
    assert session_ep._prompt_budget_bytes() == (32768 - 16384) * 4

    # auto_compact_ratio = 0 disables watermark compaction; only hard safety net runs.
    api.save_settings({"assistant": {"auto_compact_ratio": 0.0, "tool_result_keep_last": 1}})
    provider = SimpleNamespace(chat=AsyncMock(return_value={"choices": []}))
    disabled_sess = AssistantSession(registry=ToolRegistry(api=api), ai_provider=provider)
    disabled_sess._context_window_tokens = lambda: 4096  # type: ignore[method-assign]
    # Default hard ceiling = 70% = 11,468 bytes; construct a 10,000-byte prompt (>60% R, <70% hard ceiling).
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "turn 1"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "keep me when R=0",
            "tool_calls": [{"id": "old_c", "type": "function", "function": {"name": "grep_text", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "old_c", "content": json.dumps({"ok": True, "data": "x" * 9800})},
        {"role": "user", "content": "turn 2"},
    ]
    asyncio.run(disabled_sess._call_ai(msgs, []))
    sent = provider.chat.await_args.kwargs["messages"]
    assert not disabled_sess._get_compaction_state()["elided_tool_call_ids"]
    assert sent[2]["reasoning_content"] == "keep me when R=0"
    assert '"data":' in sent[3]["content"]


def test_compaction_state_persists_skips_dropped_turns_and_prunes_on_rewind(tmp_path: Path) -> None:
    """Verify to_dict/from_dict preserves compaction state identically, builder
    skips turns already folded into dropped_turn_keys without slicing by MAX_HISTORY,
    legacy elided_tool_call_ids still load, _rewind_for_regenerate prunes cleanly,
    and save_assistant_context resets compaction state."""

    provider = SimpleNamespace(chat=AsyncMock(return_value={"choices": []}))
    session = AssistantSession(ai_provider=provider)
    session._context_window_tokens = lambda: 8192  # R = 19,660 bytes
    session._tool_result_keep_last = lambda: 1  # type: ignore[method-assign]

    for t in range(8):
        ts_base = float(t * 10 + 1)
        session.history.append(ChatMessage(role="user", content=f"Goal turn {t}", timestamp=ts_base))
        session.history.append(ChatMessage(
            role="assistant",
            content="",
            reasoning_content=f"thought {t} " * 200,
            tool_calls=[{"id": f"tc_{t}", "type": "function", "function": {"name": "grep_text", "arguments": "{}"}}],
            timestamp=ts_base + 1,
        ))
        session.history.append(ChatMessage(
            role="tool",
            content=json.dumps({"ok": True, "artifact_ref": f"art-{t}", "data": "v" * 2000}),
            tool_call_id=f"tc_{t}",
            timestamp=ts_base + 2,
        ))
        session.history.append(ChatMessage(
            role="assistant",
            content=f"Conclusion {t}",
            reasoning_content=f"final thought {t} " * 80,
            timestamp=ts_base + 3,
        ))

    asyncio.run(session.chat("Goal turn 8", thinking_enabled=True))
    first_sent = [dict(m) for m in provider.chat.await_args.kwargs["messages"]]
    state_before_reload = copy.deepcopy(session._get_compaction_state())
    assert state_before_reload["dropped_turn_keys"]
    assert state_before_reload["frozen_digest"]

    # Save & reload; even if MAX_HISTORY is set tiny, full-history builder uses
    # compaction_state (not MAX_HISTORY slicing) and reproduces the exact frozen digest.
    dumped = session.to_dict()
    restored = AssistantSession.from_dict(dumped, ToolRegistry(), ai_provider=provider)
    restored.MAX_HISTORY = 4  # legacy attribute must NOT slice active history anymore
    restored_state = copy.deepcopy(restored._get_compaction_state())
    assert restored_state == json.loads(json.dumps(state_before_reload))

    restored._context_window_tokens = lambda: 131072  # below R so no new compaction event fires
    asyncio.run(restored.chat("Goal turn 9", thinking_enabled=True))
    restored_sent = provider.chat.await_args.kwargs["messages"]
    assert restored_sent[1]["content"].startswith(state_before_reload["frozen_digest"])
    assert not restored_sent[1]["content"].startswith("Goal turn 0")
    assert restored._get_compaction_state()["frozen_digest"] == state_before_reload["frozen_digest"]

    # Rewind into Goal turn 8 (after all dropped turns): dropped_turn_keys & digest SURVIVE!
    restored._rewind_for_regenerate("Goal turn 8 edited", None, user_before_ts=restored.history[-4].timestamp)
    assert restored._get_compaction_state()["dropped_turn_keys"] == state_before_reload["dropped_turn_keys"]
    assert restored._get_compaction_state()["frozen_digest"] == state_before_reload["frozen_digest"]

    # Rewind ALL THE WAY BACK to Turn 0 (with the exact same text "Goal turn 0"):
    # Turn 0 is now chunks[-1], so stale dropped_turn_keys and frozen_digest MUST be cleared!
    restored._rewind_for_regenerate("Goal turn 0", None, user_before_ts=1.0)
    assert restored._get_compaction_state()["dropped_turn_keys"] == []
    assert restored._get_compaction_state()["frozen_digest"] == ""
    assert restored._get_compaction_state()["elided_tool_call_ids"] == []

    # Backward-compatible load of legacy elided_tool_call_ids field.
    legacy = AssistantSession.from_dict({"history": [], "elided_tool_call_ids": ["legacy-tc-1"]}, ToolRegistry())
    assert "legacy-tc-1" in legacy._elided_tool_call_ids
    assert "legacy-tc-1" in legacy._get_compaction_state()["elided_tool_call_ids"]

    # save_assistant_context clears compaction state cleanly.
    api = _make_api(tmp_path)

    class _SessApi(AssistantSessionsMixin):
        def __init__(self, a):
            self.settings_mgr = a.settings_mgr
            self._assistant_sessions = {}

        def _assistant_context_is_busy(self, sid: str) -> bool:
            return False

        def _ensure_session(self, sid: str) -> AssistantSession:
            return self._assistant_sessions[sid]

    s_api = _SessApi(api)
    s_path = s_api._session_path("ctx-reset")
    s_path.parent.mkdir(parents=True, exist_ok=True)
    s_api._save_session(s_path, session, "ctx-reset")
    s_api._assistant_sessions["ctx-reset"] = session
    res = s_api.save_assistant_context("ctx-reset", [{"role": "user", "content": "fresh"}])
    assert res["ok"] is True
    assert session._get_compaction_state()["frozen_digest"] == ""
    assert session._get_compaction_state()["dropped_turn_keys"] == []
    assert first_sent  # sanity used


def test_settings_panel_exposes_auto_compact_ratio_with_i18n_keys() -> None:
    """Verify SettingsPanel.vue and i18nMessages.js wire auto_compact_ratio consistently."""
    repo = Path(__file__).resolve().parents[2]
    vue = (repo / "argusai" / "webui" / "src" / "components" / "SettingsPanel.vue").read_text(encoding="utf-8")
    i18n = (repo / "argusai" / "webui" / "src" / "i18nMessages.js").read_text(encoding="utf-8")

    assert vue.count("auto_compact_ratio: 0.6") >= 2
    assert "assistantAutoCompactPercent" in vue
    assert "normalizeAutoCompactRatio" in vue
    assert ':min="30"' in vue and ':max="95"' in vue and ':step="5"' in vue
    for key in (
        "assistantAutoCompactRatio",
        "assistantAutoCompactDisabled",
        "assistantAutoCompactRatioHint",
    ):
        assert key in vue
        assert i18n.count(f"{key}:") >= 2
    # assistantRuntimeAdvice must reflect user-configurable compaction threshold.
    assert "压缩阈值" in i18n
    assert "configured threshold" in i18n


def test_e2e_chat_loop_zero_turn_boundary_breaks_and_high_cache_hit() -> None:
    """End-to-end simulation via real AssistantSession.chat() over 14 turns x 12
    rounds with reasoning + screenshots: zero MAX_HISTORY or volatile-context
    breaks; prefix breaks occur ONLY at compaction events."""

    import base64

    reg = ToolRegistry()
    counter = {"n": 0}

    def big_read(path: str = "", **_):
        counter["n"] += 1
        res = {"ok": True, "path": path, "content": f"file {path} " + ("lorem ipsum " * 700)}
        if counter["n"] % 9 == 0:
            res["_assistant_attachments"] = [{
                "type": "image",
                "mime": "image/jpeg",
                "name": f"shot{counter['n']}.jpg",
                "width": 1280,
                "height": 720,
                "data_base64": base64.b64encode(b"\xff" * 8000).decode(),
            }]
        return res

    reg.register("big_read", "read a big file", {"path": {"type": "string"}}, big_read, required=["path"], risk="low")

    class E2EFakeAI:
        def __init__(self) -> None:
            self.calls: list[list[dict]] = []
            self.step = 0

        async def chat(self, messages=None, tools=None, thinking_enabled=None, **kw):  # noqa: ANN001
            self.calls.append(json.loads(json.dumps(messages or [], ensure_ascii=False, default=str)))
            self.step += 1
            if self.step % 13 == 0:
                return {"choices": [{"message": {
                    "role": "assistant",
                    "content": f"done {self.step}",
                    "reasoning_content": "final thought " * 50,
                }}]}
            return {"choices": [{"message": {
                "role": "assistant",
                "content": "",
                "reasoning_content": f"think {self.step} " + ("r" * 3000),
                "tool_calls": [{
                    "id": f"call_{self.step}",
                    "type": "function",
                    "function": {"name": "big_read", "arguments": json.dumps({"path": f"f{self.step}.txt"})},
                }],
            }}]}

    ai = E2EFakeAI()
    session = AssistantSession(registry=reg, ai_provider=ai)
    session._prompt_tool_names = ["big_read"]

    async def _run() -> list[tuple[int, str]]:
        compaction_snapshots: list[tuple[int, str]] = []
        for t in range(14):
            prev_snap = json.dumps(session._serialize_compaction_state(), sort_keys=True)
            await session.chat(f"user turn {t}: keep going", thinking_enabled=True)
            # Compaction snapshot changes only on rounds where compaction fired.
            compaction_snapshots.append((t, prev_snap))
        return compaction_snapshots

    # Track compaction events directly per AI request by spying on _compact_messages_with_watermark_in_place
    compaction_req_indices: set[int] = set()
    orig_compact = session._compact_messages_with_watermark_in_place

    def _wrapped_compact(messages, tools=None, *, thinking_enabled=None):  # noqa: ANN001
        req_no = len(ai.calls)
        before = json.dumps(session._serialize_compaction_state(), sort_keys=True)
        out = orig_compact(messages, tools, thinking_enabled=thinking_enabled)
        after = json.dumps(session._serialize_compaction_state(), sort_keys=True)
        if after != before:
            compaction_req_indices.add(req_no)
        return out

    session._compact_messages_with_watermark_in_place = _wrapped_compact  # type: ignore[method-assign]
    asyncio.run(_run())

    assert len(ai.calls) == 182
    assert 1 <= len(compaction_req_indices) <= 12

    def _ser(m: dict) -> str:
        return json.dumps(m, ensure_ascii=False, sort_keys=True)

    hit = total = 0
    non_compact_breaks: list[int] = []
    prev_parts: list[str] | None = None
    for idx, msgs in enumerate(ai.calls):
        parts = [_ser(m) for m in msgs]
        size = sum(len(p) for p in parts)
        common = 0
        if prev_parts is not None:
            for a, b in zip(prev_parts, parts):
                if a != b:
                    break
                common += len(a)
            if idx not in compaction_req_indices and prev_parts != parts[: len(prev_parts)]:
                non_compact_breaks.append(idx)
        hit += common
        total += size
        prev_parts = parts

    assert not non_compact_breaks, f"unexpected prefix break outside compaction events at requests: {non_compact_breaks}"
    est_hit = hit / max(1, total)
    assert est_hit >= 0.90, f"expected high cache hit (>=90%), got {est_hit:.1%}"


def test_single_turn_250_plus_rounds_keeps_real_user_message_always() -> None:
    """A single turn exceeding 500 messages (>250 rounds) must NEVER slice out
    its real user message and must keep every request within hard ceiling."""

    reg = ToolRegistry()
    reg.register(
        "echo_tool",
        "echo",
        {"i": {"type": "integer"}},
        lambda i=0, **_: {"ok": True, "i": i, "data": "d" * 600},
        required=["i"],
        risk="low",
    )

    class LongTurnAI:
        def __init__(self) -> None:
            self.calls = 0
            self.saw_user_goal: list[bool] = []
            self.within_hard: list[bool] = []

        async def chat(self, messages=None, tools=None, thinking_enabled=None, **kw):  # noqa: ANN001
            self.calls += 1
            msgs = list(messages or [])
            user_ok = any(
                m.get("role") == "user" and "SINGLE_TURN_PRIMARY_GOAL" in str(m.get("content") or "")
                for m in msgs
            )
            self.saw_user_goal.append(user_ok)
            self.within_hard.append(session._prompt_size_bytes(msgs, tools)[0] <= session._prompt_budget_bytes())
            if self.calls <= 255:
                return {"choices": [{"message": {
                    "role": "assistant",
                    "content": "",
                    "reasoning_content": f"step {self.calls} thought",
                    "tool_calls": [{
                        "id": f"single_{self.calls}",
                        "type": "function",
                        "function": {"name": "echo_tool", "arguments": json.dumps({"i": self.calls})},
                    }],
                }}]}
            return {"choices": [{"message": {"role": "assistant", "content": "finished 255 rounds"}}]}

    ai = LongTurnAI()
    session = AssistantSession(registry=reg, ai_provider=ai)
    session._prompt_tool_names = ["echo_tool"]
    session._context_window_tokens = lambda: 65536  # type: ignore[method-assign]
    resp = asyncio.run(session.chat("SINGLE_TURN_PRIMARY_GOAL: complete 255 steps", thinking_enabled=True))
    assert resp.status == "done"
    assert ai.calls == 256
    assert len(session.history) > 500
    assert all(ai.saw_user_goal), "real user message vanished mid-turn"
    assert all(ai.within_hard), "prompt exceeded hard ceiling during long single turn"


def test_frozen_prompt_context_persistence_ui_exclusion_cap_and_regenerate(tmp_path: Path) -> None:
    """Verify ChatMessage.prompt_context freezes volatile context per turn,
    replays byte-identically on subsequent turns, omits Long-term Conversation
    Summary, caps <= 4KB, excludes from UI/memory_index, drops cleanly on
    folding, and recomputes on regenerate."""

    from argusai.core.tools.case_mcp import _resolve_case_store

    api = _make_api(tmp_path)
    store = _resolve_case_store(api)
    created = store.create_case(title="Frozen Ctx Case", target={"type": "url", "value": "https://frozen.example"})
    cid = created["id"]
    store.upsert_target_map(cid, nodes=[{"id": "n1", "kind": "endpoint", "value": "/api/v1", "label": "ENDPOINT_ALPHA"}])

    sent_calls: list[list[dict]] = []

    class CaptureAI:
        async def chat(self, messages=None, tools=None, thinking_enabled=None, **kw):  # noqa: ANN001
            sent_calls.append(json.loads(json.dumps(messages or [], ensure_ascii=False, default=str)))
            return {"choices": [{"message": {"role": "assistant", "content": "ack reply"}}]}

    reg = ToolRegistry(api=api)
    session = AssistantSession(registry=reg, ai_provider=CaptureAI())
    session.current_case_id = cid
    session.memory_summary = "LEGACY_SUMMARY_SHOULD_NOT_REPEAT " * 120
    session._prompt_tool_names = []

    # Turn 0 with huge UI context + target map
    huge_ui_ctx = {"page": "tasks", "details": "x" * 10000}
    asyncio.run(session.chat("Audit alpha endpoint", context=huge_ui_ctx))
    user0 = session.history[0]
    assert user0.content == "Audit alpha endpoint"
    assert user0.prompt_context
    assert len(user0.prompt_context) <= 4096
    assert "Long-term Conversation Summary" not in user0.prompt_context
    assert "ENDPOINT_ALPHA" in user0.prompt_context
    frozen_u0_wire = sent_calls[0][1]["content"]

    # Mutate Target Map before Turn 1: Turn 0's frozen prompt_context MUST replay verbatim!
    store.upsert_target_map(cid, nodes=[{"id": "n2", "kind": "endpoint", "value": "/api/v2", "label": "ENDPOINT_BETA"}])
    asyncio.run(session.chat("Check beta endpoint", context={"page": "proxy"}))
    assert sent_calls[1][1]["content"] == frozen_u0_wire
    assert "ENDPOINT_BETA" in sent_calls[1][3]["content"]
    assert "ENDPOINT_BETA" not in sent_calls[1][1]["content"]

    # UI projection / context editor & memory_index stay completely clean of prompt_context.
    class _SessApi(AssistantSessionsMixin):
        def __init__(self, a, s):
            self.settings_mgr = a.settings_mgr
            self._assistant_sessions = {"s1": s}

        def _assistant_context_is_busy(self, sid: str) -> bool:
            return False

    s_api = _SessApi(api, session)
    s_path = s_api._session_path("s1")
    s_path.parent.mkdir(parents=True, exist_ok=True)
    s_api._save_session(s_path, session, "s1")
    ctx_view = s_api.get_assistant_context("s1")
    assert [m["content"] for m in ctx_view["messages"]] == [
        "Audit alpha endpoint", "ack reply", "Check beta endpoint", "ack reply"
    ]
    session.rebuild_memory()
    for entry in session.memory_index:
        assert "Active Target Map" not in entry["text"]
        assert "Relevant Past Context" not in entry["text"]

    # Reload via to_dict / from_dict preserves prompt_context verbatim.
    restored = AssistantSession.from_dict(session.to_dict(), reg, ai_provider=CaptureAI())
    assert restored.history[0].prompt_context == user0.prompt_context
    assert restored.history[0].content == "Audit alpha endpoint"

    # Regenerate recomputes fresh prompt_context on the replaced turn (picks up ENDPOINT_BETA!).
    asyncio.run(restored.chat(
        "Audit alpha regenerated",
        regenerate=True,
        regenerate_user_before=user0.timestamp,
        context={"page": "tasks"},
    ))
    assert "ENDPOINT_BETA" in restored.history[0].prompt_context
    assert restored.history[0].content == "Audit alpha regenerated"

    # When a turn folds into frozen_digest, its frozen prompt_context is NOT pasted into digest goals.
    goals: list[str] = []
    session._collect_chunk_digest([
        {"role": "user", "content": "Clean goal only" + user0.prompt_context, "_prompt_ctx_chars": len(user0.prompt_context)},
    ], 0, 1, goals, [], {})
    assert goals == ["Clean goal only"]


def test_history_safety_cap_folds_old_turns_in_one_turn_aligned_jump() -> None:
    """When surviving messages exceed _HISTORY_SAFETY_CAP (e.g. auto_compact_ratio=0),
    oldest whole turns fold in one jump down to _HISTORY_SAFETY_LOW_WATER while
    preserving the active turn."""

    provider = SimpleNamespace(chat=AsyncMock(return_value={"choices": [{"message": {"role": "assistant", "content": "ok"}}]}))
    session = AssistantSession(ai_provider=provider)
    session._HISTORY_SAFETY_CAP = 20
    session._HISTORY_SAFETY_LOW_WATER = 8
    session._auto_compact_ratio = lambda: 0.0  # type: ignore[method-assign]

    for t in range(12):  # 12 turns x 2 msgs = 24 msgs > cap 20
        session.history.append(ChatMessage(role="user", content=f"Turn {t} goal", timestamp=float(t * 2 + 1)))
        session.history.append(ChatMessage(role="assistant", content=f"Turn {t} done", timestamp=float(t * 2 + 2)))

    asyncio.run(session.chat("Final active turn", thinking_enabled=False))
    sent = provider.chat.await_args.kwargs["messages"]
    state = session._get_compaction_state()
    assert len(state["dropped_turn_keys"]) >= 8
    assert state["frozen_digest"]
    assert any(m.get("role") == "user" and "Final active turn" in str(m.get("content") or "") for m in sent)
    assert len(sent) <= 12
    # memory_summary derives from compaction_state's folded turns.
    session.rebuild_memory()
    assert "Turn 0 goal" in session.memory_summary


def test_multi_watermark_structured_checkpoint_and_optional_llm_synthesis() -> None:
    """Across watermark folds, structured <compaction_checkpoint> preserves endpoints,
    masked auth clues, workspace files, findings, and optional one-shot LLM checkpoint
    summaries without busting prefix stability on subsequent turns."""

    call_log: list[dict] = []

    async def _fake_chat(*, messages, tools=None, thinking_enabled=None):
        call_log.append({"messages": list(messages), "tools": tools, "thinking_enabled": thinking_enabled})
        sys_text = str(messages[0].get("content") or "") if messages else ""
        if tools is None and "检查点归纳器" in sys_text:
            return {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "- 鉴权: X-Auth-Token 已确认有效\n- 接口: POST /api/v2/export 存在越权读取",
                    }
                }],
                "_cache_usage": {"input_tokens": 120, "output_tokens": 40, "cache_read_tokens": 0},
            }
        return {"choices": [{"message": {"role": "assistant", "content": "收到"}}]}

    provider = SimpleNamespace(chat=AsyncMock(side_effect=_fake_chat), config=SimpleNamespace(context_window=24000))
    session = AssistantSession(ai_provider=provider)
    session._auto_compact_ratio = lambda: 0.60  # trigger_bytes = 24000 * 0.60 * 4 = 57,600
    session._force_compact_llm_checkpoint = True

    # Seed rich security history that exceeds trigger_bytes so Turn 0 & Turn 1 fold into <compaction_checkpoint>.
    session.history.extend([
        ChatMessage(
            role="user",
            content="审计 https://target.example/api/v2/export 接口鉴权",
            timestamp=1.0,
        ),
        ChatMessage(
            role="assistant",
            content="开始验证接口\n- 已确认 /api/v2/export 支持导出参数",
            tool_calls=[{"id": "tc-1", "type": "function", "function": {"name": "run_python_snippet", "arguments": "{}"}}],
            timestamp=2.0,
        ),
        ChatMessage(
            role="tool",
            tool_call_id="tc-1",
            content=json.dumps({
                "ok": True,
                "relative_path": "scripts/poc_export.py",
                "severity": "high",
                "title": "Export IDOR",
                "artifact_ref": "art-export-1",
                "headers_seen": "X-Auth-Token=super_secret_jwt_token_value_123456",
                "body": "A" * 12000,
            }, ensure_ascii=False),
            timestamp=3.0,
        ),
        ChatMessage(
            role="assistant",
            content="阶段小结\n- 成功写出复现脚本并捕获越权响应\n" + ("补充细节" * 1800),
            timestamp=4.0,
        ),
        ChatMessage(
            role="user",
            content="继续检查第二个模块 " + ("上下文填充" * 800),
            timestamp=5.0,
        ),
        ChatMessage(
            role="assistant",
            content="第二个模块初步排查完成",
            timestamp=6.0,
        ),
    ])

    #Water-mark crossing turn: triggers ONE LLM checkpoint call + ONE normal turn call = 2 calls.
    asyncio.run(session.chat("现在汇报汇总状态", thinking_enabled=False))
    assert len(call_log) == 2
    assert call_log[0]["tools"] is None
    sent_turn1 = call_log[1]["messages"]
    digest1 = session._get_compaction_state()["frozen_digest"]

    assert '<compaction_checkpoint generation="1">' in digest1
    assert "跨水位检查点摘要:" in digest1
    assert "POST /api/v2/export 存在越权读取" in digest1
    assert "https://target.example/api/v2/export" in digest1
    assert "scripts/poc_export.py" in digest1
    assert "severity=high" in digest1
    # Raw secret token value must be masked, never leaked verbatim in checkpoint digest!
    assert "super_secret_jwt_token_value_123456" not in digest1
    assert "X-Auth-Token=supe" in digest1
    assert sent_turn1[1]["content"].startswith(digest1)

    # Next turn stays below trigger_bytes -> ZERO extra LLM checkpoint calls, byte-identical frozen_digest!
    call_log.clear()
    asyncio.run(session.chat("短追问一句", thinking_enabled=False))
    assert len(call_log) == 1
    assert session._get_compaction_state()["frozen_digest"] == digest1
    assert call_log[0]["messages"][1]["content"].startswith(digest1)

    # Persist & reload preserves watermark_generation, llm_checkpoint, and frozen_digest verbatim.
    reloaded = AssistantSession.from_dict(session.to_dict(), registry=session.registry, ai_provider=provider)
    assert reloaded._get_compaction_state()["watermark_generation"] == 1
    assert reloaded._get_compaction_state()["llm_checkpoint"] == session._get_compaction_state()["llm_checkpoint"]
    assert reloaded._get_compaction_state()["frozen_digest"] == digest1



"""Final budgeter auto-compact (Loom22 §12.6).

When the prompt is over budget the budgeter drops the oldest user-turn chunks,
but must first fold their task-critical gist (goals / conclusions / artifact
refs) into a digest prepended to the surviving context — instead of losing it.
The surviving message *structure* (roles, count, tool_use/tool_result pairing)
must stay intact so no provider 400s on the next turn.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from argusai.core.agent_runtimes import normalize_session_runtime_binding
from argusai.core.assistant.session import AssistantSession


def _messages() -> list[dict]:
    msgs: list[dict] = [{"role": "system", "content": "SYS " + ("x" * 200)}]
    for i in range(6):
        msgs.append({"role": "user", "content": f"目标{i}: " + ("padding描述 " * 30)})
        msgs.append({
            "role": "assistant",
            "content": f"结论{i}: 已分析第 {i} 步 " + ("细节 " * 20),
            "tool_calls": [{"id": f"tc{i}", "type": "function",
                            "function": {"name": "grep_text", "arguments": "{}"}}],
        })
        msgs.append({
            "role": "tool",
            "tool_call_id": f"tc{i}",
            "content": json.dumps({"ok": True, "artifact_ref": f"art-{i}", "data": "y" * 400}),
        })
    return msgs


def _check_tool_pairing(msgs: list[dict]) -> None:
    open_ids: set[str] = set()
    for m in msgs:
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                if tc.get("id"):
                    open_ids.add(tc["id"])
        elif m.get("role") == "tool":
            tid = m.get("tool_call_id")
            assert tid in open_ids, f"orphan tool result {tid!r}"


def _run(session: AssistantSession, budget: int) -> list[dict]:
    session._prompt_budget_bytes = lambda: budget  # type: ignore[assignment]
    msgs = _messages()
    session._enforce_prompt_budget_in_place(msgs, [])
    return msgs


def test_autocompact_preserves_oldest_goal_and_refs() -> None:
    session = AssistantSession()
    msgs = _run(session, budget=2500)
    blob = "\n".join(str(m.get("content") or "") for m in msgs)
    # Oldest turns were dropped (count shrank) but their gist survives.
    assert len(msgs) < len(_messages())
    assert "目标0" in blob, "oldest user goal must be carried in the digest"
    assert "art-0" in blob, "oldest artifact_ref recovery path must survive"
    assert session._DIGEST_BEGIN in blob


def test_autocompact_keeps_structure_valid() -> None:
    session = AssistantSession()
    msgs = _run(session, budget=2500)
    assert msgs[0]["role"] == "system"
    assert msgs[1]["role"] == "user", "first non-system message must remain a user turn"
    _check_tool_pairing(msgs)


def test_digest_is_deterministic_idempotent() -> None:
    session = AssistantSession()
    first = "\n".join(str(m.get("content") or "") for m in _run(session, budget=2500))
    second = "\n".join(str(m.get("content") or "") for m in _run(session, budget=2500))
    assert first == second, "same history must yield byte-identical digest (cache-friendly)"


def test_under_budget_is_left_untouched() -> None:
    session = AssistantSession()
    msgs = _run(session, budget=10_000_000)
    assert msgs == _messages(), "nothing should change when well under budget"


def _batch(**results: str) -> list[dict]:
    calls = [
        {"id": tid, "type": "function", "function": {"name": "codebase_read", "arguments": "{}"}}
        for tid in results
    ]
    return [
        {"role": "assistant", "content": "", "tool_calls": calls},
        *({"role": "tool", "tool_call_id": tid, "content": text} for tid, text in results.items()),
    ]


def test_project_read_reaches_provider_when_schema_pushes_request_over_budget(tmp_path: Path) -> None:
    from argusai.core.tools.sandbox_code import codebase_read

    provider = SimpleNamespace(chat=AsyncMock(return_value={"choices": []}))
    session = AssistantSession(ai_provider=provider)
    session.runtime_binding = normalize_session_runtime_binding({
        "workspace_mode": "project", "project_dir": str(tmp_path),
    })
    api = SimpleNamespace()
    (tmp_path / "demo.txt").write_text("文件内容已读到", encoding="utf-8")
    result = codebase_read(api, path="demo.txt", _session=session, _session_id="local")
    assert result["ok"] and "文件内容已读到" in result["content"]

    latest = session._tool_result_to_prompt("codebase_read", result)
    older = json.dumps({"ok": True, "content": "a" * 3000})
    transcript = [
        {"role": "system", "content": "sys"}, {"role": "user", "content": "读取文件"},
        *_batch(first=older), *_batch(second=older), *_batch(latest=latest),
    ]
    tools = [{"type": "function", "function": {"name": "codebase_read", "description": "x" * 1200}}]
    budget = session._prompt_size_bytes(transcript, tools)[0] - 1
    session._prompt_budget_bytes = lambda: budget
    asyncio.run(session._call_ai(transcript, tools))
    sent = provider.chat.await_args.kwargs["messages"]
    assert json.loads(sent[3]["content"])["_elided"]
    assert sent[4:] == transcript[4:], "only the oldest result needed to shrink"
    assert "文件内容已读到" in sent[-1]["content"]
    assert transcript[3]["content"] == older
    assert session._prompt_size_bytes(sent, tools)[0] <= budget
    _check_tool_pairing(sent)


def test_old_turn_dropped_before_compacting_current_results() -> None:
    session = AssistantSession()
    session._prompt_budget_bytes = lambda: 4096
    batch = _batch(one="first" * 200, two="second" * 200)
    msgs = [
        {"role": "system", "content": "sys"}, {"role": "user", "content": "旧目标" + "x" * 5000},
        {"role": "user", "content": "当前目标"}, *batch,
    ]
    session._enforce_prompt_budget_in_place(msgs, [])
    assert msgs[2:] == batch
    assert "旧目标" in msgs[1]["content"] and "当前目标" in msgs[1]["content"]
    assert session._prompt_size_bytes(msgs)[0] <= 4096


def test_parallel_results_share_space_and_keep_small_result_intact() -> None:
    session = AssistantSession()
    session._context_window_tokens = lambda: 4096
    session._tool_result_keep_last = lambda: 1
    large = json.dumps({"ok": True, "artifact_ref": "ref-one",
                        "content": "首行" + '中文"\n' * 1500 + "末行"}, ensure_ascii=False)
    small = json.dumps({"ok": True, "content": "short" * 40})
    batch = _batch(one=large, two=small, three=large)
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "read"}, *batch]
    session._compact_messages_with_watermark_in_place(msgs, [])
    assert msgs[2:] == batch
    session._enforce_prompt_budget_in_place(msgs, [])
    assert msgs[-2]["content"] == small
    for msg in (msgs[-3], msgs[-1]):
        payload = json.loads(msg["content"])
        assert payload["_truncated"] and payload["ok"] and payload["artifact_ref"] == "ref-one"
        assert "首行" in payload["preview"] and "末行" in payload["preview"]
    assert session._prompt_size_bytes(msgs)[0] <= session._prompt_budget_bytes()
    assert batch[1]["content"] == large
    _check_tool_pairing(msgs)


def test_continuation_keeps_the_real_user_and_latest_batch_in_both_modes(tmp_path: Path) -> None:
    from argusai.core.assistant.tools import build_tool_registry

    for mode in ("sandbox", "project"):
        provider = SimpleNamespace(chat=AsyncMock(return_value={"choices": []}))
        session = AssistantSession(registry=build_tool_registry(None), ai_provider=provider)
        session.runtime_binding = normalize_session_runtime_binding({
            "workspace_mode": mode, "project_dir": str(tmp_path) if mode == "project" else "",
        })
        session._context_window_tokens = lambda: 32768
        tools = session.registry.to_openai_tools(session._core_prompt_tool_names())
        msgs = [
            {"role": "system", "content": "system" + session._workspace_capability_note()},
            {"role": "user", "content": "整理这份说明"},
        ]
        for n in range(40):
            body = json.dumps({"artifact_ref": f"ref-{n}", "content": "z" * 1000})
            batch = _batch(**{f"call-{n}": body})
            batch[0]["reasoning_content"] = "r" * 2500
            msgs.extend(batch)
        msgs.append({"role": "user", "_in_turn": True, "content": session._build_budget_decision_prompt(40)})
        asyncio.run(session._call_ai(msgs, tools))
        sent = provider.chat.await_args.kwargs["messages"]
        assert sent[0] == msgs[0]
        assert "整理这份说明" in sent[1]["content"] and "ref-0" in sent[1]["content"]
        assert sent[-3:-1] == msgs[-3:-1]
        assert sent[-1] == {"role": "user", "content": msgs[-1]["content"]}
        assert session._prompt_size_bytes(sent, tools)[0] <= session._prompt_budget_bytes()
        assert len(sent) < len(msgs) == 83
        assert msgs[1]["content"] == "整理这份说明" and msgs[-1]["_in_turn"]
        _check_tool_pairing(sent)


def test_image_base64_excluded_from_budget_and_last_prompt_bytes() -> None:
    provider = SimpleNamespace(chat=AsyncMock(return_value={"choices": []}))
    session = AssistantSession(ai_provider=provider)
    session._context_window_tokens = lambda: 131072
    huge_b64 = "A" * 3_200_000  # ~3.2 MB base64 image payload
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "inspect screenshot"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "shot1", "type": "function", "function": {"name": "browser_screenshot", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "shot1", "content": json.dumps({"ok": True, "path": "screenshots/a.png"})},
        {
            "role": "user",
            "_in_turn": True,
            "content": "Visual attachment(s) captured by browser_screenshot: a.png",
            "attachments": [{"type": "image", "mime": "image/jpeg", "name": "a.png", "data_base64": huge_b64}],
        },
    ]
    total_est, msg_est, _ = session._prompt_size_bytes(msgs)
    assert total_est < 20_000, f"image base64 must not count as text: {total_est}"
    assert msg_est >= 6400

    asyncio.run(session._call_ai(msgs, []))
    sent = provider.chat.await_args.kwargs["messages"]
    assert session.last_prompt_bytes == total_est
    assert sent[-2]["role"] == "tool" and "screenshots/a.png" in sent[-2]["content"]
    assert sent[-1]["attachments"][0]["data_base64"] == huge_b64


def test_visual_attachments_stay_below_R_and_evict_above_R_on_request_copy_only() -> None:
    provider = SimpleNamespace(chat=AsyncMock(return_value={"choices": []}))
    session = AssistantSession(ai_provider=provider)
    session._context_window_tokens = lambda: 131072
    msgs: list[dict] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "check all screenshots"},
    ]
    for i in range(4):
        msgs.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": f"s{i}", "type": "function", "function": {"name": "browser_screenshot", "arguments": "{}"}}],
        })
        msgs.append({
            "role": "tool",
            "tool_call_id": f"s{i}",
            "content": json.dumps({"ok": True, "path": f"shots/s{i}.png"}),
        })
        session._append_visual_tool_attachments(
            msgs,
            [{
                "type": "image",
                "mime": "image/jpeg",
                "name": f"s{i}.png",
                "path": f"shots/s{i}.png",
                "url": f"https://example.com/{i}",
                "tool": "browser_screenshot",
                "data_base64": "B" * 1000,
            }],
            source="visual_tool",
        )
        assert "YOUR OWN tool call `browser_screenshot`" in msgs[-1]["content"]
        assert f"https://example.com/{i}" in msgs[-1]["content"]

    # Below R: all screenshots stay verbatim (no sliding keep_recent=2 eviction).
    asyncio.run(session._call_ai(msgs, []))
    sent_below = provider.chat.await_args.kwargs["messages"]
    assert len([m for m in sent_below if m.get("attachments")]) == 4

    # Cross R: compaction event replaces older rounds' screenshots while keeping newest rounds intact.
    session._context_window_tokens = lambda: 8192  # R = 60% = 19,660 bytes < 4 * 6400
    asyncio.run(session._call_ai(msgs, []))
    sent = provider.chat.await_args.kwargs["messages"]
    attached_msgs = [m for m in sent if m.get("attachments")]
    assert len(attached_msgs) == 2
    assert attached_msgs[0]["attachments"][0]["name"] == "s2.png"
    assert attached_msgs[1]["attachments"][0]["name"] == "s3.png"
    blob = "\n".join(str(m.get("content") or "") for m in sent)
    assert "screenshot s0.png removed from context" in blob
    assert "shots/s0.png" in blob
    assert "vision_inspect_image" in blob
    assert "screenshot s1.png removed from context" in blob
    # Persisted history & caller msgs must not be mutated destructively.
    assert len([m for m in session.history if m.attachments]) == 4
    assert all(m.get("attachments") for m in msgs if m.get("_in_turn"))


def test_older_tool_rounds_drops_paired_in_turn_attachment_cleanly() -> None:
    session = AssistantSession()
    session._prompt_budget_bytes = lambda: 400
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "主任务"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "old1", "type": "function", "function": {"name": "browser_screenshot", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "old1", "content": json.dumps({"ok": True, "data": "x" * 1500})},
        {"role": "user", "_in_turn": True, "content": "Visual attachment(s) captured by browser_screenshot: old.png", "attachments": [{"type": "image", "mime": "image/jpeg", "name": "old.png", "data_base64": "AAA"}]},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "new1", "type": "function", "function": {"name": "read_text_file", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "new1", "content": json.dumps({"ok": True, "content": "latest result"})},
    ]
    session._enforce_prompt_budget_in_place(msgs, [])
    # Old round + its paired _in_turn attachment must be dropped together,
    # leaving no consecutive user messages and keeping latest result intact.
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "tool"]
    assert "latest result" in msgs[-1]["content"]
    _check_tool_pairing(msgs)


def test_tool_result_hint_preserves_decision_and_error_keys_within_300_cap() -> None:
    session = AssistantSession()
    session._tool_result_summary_cap = lambda: 300
    payload = json.dumps({
        "ok": False,
        "error_code": "auto_approve_no_user",
        "stopped": False,
        "delivered_to_user": False,
        "auto_continued": True,
        "agent_must_choose": True,
        "skipped": False,
        "reason": "agent_self_decide",
        "hint": "long " * 80,
    }, ensure_ascii=False)
    hint = session._tool_result_hint(payload, flag="_elided")
    assert hint["ok"] is False
    assert hint["error_code"] == "auto_approve_no_user"
    assert hint["stopped"] is False
    assert hint["delivered_to_user"] is False
    assert hint["auto_continued"] is True
    assert hint["agent_must_choose"] is True
    assert "artifact_read" in hint["_note"]
    assert len(json.dumps(hint, ensure_ascii=False)) <= 300


def test_prior_turn_reasoning_kept_below_R_and_stripped_on_compact() -> None:
    provider = SimpleNamespace(chat=AsyncMock(return_value={"choices": []}))
    session = AssistantSession(ai_provider=provider)
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "turn 1"},
        {"role": "assistant", "content": "ans 1", "reasoning_content": "old thought " * 800},
        {"role": "user", "content": "turn 2"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "current thought",
            "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "read_text_file", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "t1", "content": '{"ok": true}'},
        {"role": "user", "_in_turn": True, "content": "[系统] 内部提示"},
    ]
    # Below R (128K): previous turn's reasoning stays verbatim for prefix cache hits.
    session._context_window_tokens = lambda: 131072
    asyncio.run(session._call_ai(msgs, []))
    sent_below = provider.chat.await_args.kwargs["messages"]
    assert sent_below[2]["reasoning_content"] == "old thought " * 800
    assert sent_below[4]["reasoning_content"] == "current thought"

    # Exceeds R (4096 * 0.60 * 4 = 9830 bytes): compaction strips turn 1 reasoning, keeps current turn.
    session._context_window_tokens = lambda: 4096
    asyncio.run(session._call_ai(msgs, []))
    sent = provider.chat.await_args.kwargs["messages"]
    assert "reasoning_content" not in sent[2]
    assert sent[4]["reasoning_content"] == "current thought"
    assert "reasoning_content" in msgs[2]  # caller copy untouched


def test_prior_turn_reasoning_kept_with_opt_in_and_anthropic_provider_content_untouched() -> None:
    provider = SimpleNamespace(
        config=SimpleNamespace(extra_body={"replay_reasoning_content_all_turns": True}, context_window=8192),
        chat=AsyncMock(return_value={"choices": []}),
    )
    session = AssistantSession(ai_provider=provider)
    session._tool_result_keep_last = lambda: 1  # type: ignore[assignment]
    # 8192 window -> R = 19,660 bytes; big old tool result triggers Phase 1 compaction
    # without needing Phase 2 to drop turn 1.
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "turn 1"},
        {
            "role": "assistant",
            "content": "ans 1",
            "reasoning_content": "old thought",
            "provider_content": [{"type": "thinking", "thinking": "keep me", "signature": "sig"}],
            "tool_calls": [{"id": "t_old", "type": "function", "function": {"name": "grep_text", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "t_old", "content": json.dumps({"ok": True, "data": "x" * 20000})},
        {"role": "user", "content": "turn 2"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "t_cur", "type": "function", "function": {"name": "read_text_file", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "t_cur", "content": '{"ok": true}'},
    ]
    asyncio.run(session._call_ai(msgs, []))
    sent = provider.chat.await_args.kwargs["messages"]
    assert sent[2]["reasoning_content"] == "old thought"
    assert sent[2]["provider_content"][0]["type"] == "thinking"

    # Without opt-in, fresh compaction strips old reasoning_content while Anthropic provider_content stays intact.
    session2 = AssistantSession(ai_provider=provider)
    session2._tool_result_keep_last = lambda: 1  # type: ignore[assignment]
    provider.config.extra_body = {}
    asyncio.run(session2._call_ai(msgs, []))
    sent2 = provider.chat.await_args.kwargs["messages"]
    assert "reasoning_content" not in sent2[2]
    assert sent2[2]["provider_content"][0]["type"] == "thinking"

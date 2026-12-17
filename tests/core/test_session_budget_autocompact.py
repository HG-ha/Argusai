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
    session._compact_old_tool_results_in_place(msgs)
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

"""Regression tests for local Agent (ACP) vs ArgusAI native conversation UI parity."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from rich.console import Console

from argusai.cli.cards import print_ui_card
from argusai.core.agent_runtimes import normalize_session_runtime_binding
from argusai.core.assistant import AssistantSession, ChatMessage
from argusai.core.assistant.tools import ToolRegistry
from argusai.gui.assistant_run import AssistantRunMixin
from argusai.gui.assistant_sessions import AssistantSessionsMixin
from argusai.gui.assistant_stream import AssistantStreamMixin
from argusai.gui.assistant_tools import AssistantToolsMixin

ROOT = Path(__file__).resolve().parents[2]
WEBUI = ROOT / "argusai" / "webui"
PANEL = WEBUI / "src" / "components" / "AssistantPanel.vue"
CARD = WEBUI / "src" / "components" / "assistant" / "cards" / "AssistantCard.vue"
VUE = WEBUI / "node_modules" / "vue" / "index.mjs"
NODE = shutil.which("node")


class _SettingsMgr:
    def __init__(self, sessions_dir: Path, *, endpoints=None) -> None:
        self._settings = SimpleNamespace(
            sessions_dir=str(sessions_dir),
            data_root=str(sessions_dir / "data"),
            assistant_turn_deadline_seconds=604800,
            ai_enabled=bool(endpoints),
            ai_endpoints=list(endpoints or []),
            ai_active_endpoint=0,
            agent_runtimes=[
                {
                    "id": "fake-acp",
                    "name": "Fake ACP",
                    "backend": "acp",
                    "enabled": True,
                    "command": "fake-acp",
                }
            ],
        )

    def get(self):
        return self._settings


class _CombinedApi(
    AssistantRunMixin,
    AssistantSessionsMixin,
    AssistantStreamMixin,
    AssistantToolsMixin,
):
    def __init__(self, sessions_dir: Path, *, endpoints=None) -> None:
        self.settings_mgr = _SettingsMgr(sessions_dir, endpoints=endpoints)
        self._assistant_sessions: dict[str, AssistantSession] = {}
        self._assistant_streams: dict[str, dict] = {}
        self._assistant_running_sessions: set[str] = set()
        self._assistant_run_lock = threading.Lock()
        self._active_acp_turns: dict[str, object] = {}
        self._assistant_tool_broker = SimpleNamespace(
            register_session=lambda *_args, **_kwargs: "token",
            mcp_server=lambda *_args: {},
            permission_handler=lambda *_args: None,
            unregister=lambda *_args: None,
        )

    @property
    def _sessions_dir(self) -> Path:
        path = Path(self.settings_mgr.get().sessions_dir)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _validate_session_id(self, session_id: str) -> str:
        from argusai.core.paths import validate_session_id

        return validate_session_id(session_id)


def _setup_acp_session(
    tmp_path: Path,
    *,
    session_id: str = "sess-acp",
    runtime_overrides: dict | None = None,
    endpoints=None,
) -> tuple[_CombinedApi, AssistantSession]:
    api = _CombinedApi(tmp_path, endpoints=endpoints)
    session = AssistantSession(registry=ToolRegistry(api=api, session_id=session_id))
    binding_raw = {
        "runtime_id": "fake-acp",
        "acp_session_id": "remote-1",
        "locked": True,
        **(runtime_overrides or {}),
    }
    session.runtime_binding = normalize_session_runtime_binding(binding_raw)
    api._assistant_sessions[session_id] = session
    api._ensure_session = lambda sid: api._assistant_sessions[sid]
    api._assistant_runtime_binding = lambda sid, _req: api._assistant_sessions[sid].runtime_binding
    api._save_session(api._session_path(session_id), session, "ACP Test")
    return api, session


def _acp_result(**overrides):
    payload = {
        "ok": True,
        "text": "Done",
        "acp_session_id": "remote-2",
        "updates": [],
        "config_options": [],
        "usage": {},
        "context_used": 0,
        "context_window": 0,
        **overrides,
    }
    return SimpleNamespace(to_dict=lambda: payload)


def test_acp_turn_omits_runtime_trace_and_normalizes_plan_to_todo_list(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api, session = _setup_acp_session(tmp_path)
    streamed_blocks: list[dict] = []

    async def _run(_runtime, _binding, **kwargs):
        kwargs["on_update"]({
            "sessionUpdate": "plan",
            "entries": [
                {"content": "Inspect target", "status": "completed", "priority": "high"},
                {"content": "Verify finding", "status": "in_progress", "priority": "medium"},
            ],
        })
        kwargs["on_update"]({
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "Plan executed."},
        })
        return _acp_result(text="Plan executed.")

    monkeypatch.setattr("argusai.core.agent_runtimes.run_acp_turn", _run)
    result = api._run_acp_assistant_turn(
        {"session_id": "sess-acp", "message": "Audit app"},
        on_block=streamed_blocks.append,
    )

    assert result["ok"] is True
    assert all(b.get("type") != "runtime_trace" for b in streamed_blocks)
    assert all(b.get("type") != "runtime_trace" for b in result["blocks"])
    assert all(
        b.get("type") != "runtime_trace"
        for msg in session.history
        for b in (msg.blocks or [])
    )

    todo_blocks = [b for b in streamed_blocks if b.get("type") == "todo_list"]
    assert len(todo_blocks) == 1
    assert "items" not in todo_blocks[0]
    assert [t["content"] for t in todo_blocks[0]["todos"]] == [
        "Inspect target",
        "Verify finding",
    ]
    assert [t["status"] for t in todo_blocks[0]["todos"]] == [
        "completed",
        "in_progress",
    ]
    # Persisted on final assistant message without mutating ArgusAI's own continuation guard.
    persisted_todos = [
        b for b in (session.history[-1].blocks or []) if b.get("type") == "todo_list"
    ]
    assert len(persisted_todos) == 1
    assert persisted_todos[0]["todos"] == todo_blocks[0]["todos"]
    assert session.todos == []


def test_acp_turn_splits_segments_captures_native_tools_and_dedupes_thought(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api, session = _setup_acp_session(tmp_path)
    statuses: list[str] = []
    segments_started: list[int] = []
    streamed_blocks: list[dict] = []

    async def _run(_runtime, _binding, **kwargs):
        # Multiple thought chunks in a single phase should emit only one thinking status.
        kwargs["on_update"]({
            "sessionUpdate": "agent_thought_chunk",
            "content": {"type": "text", "text": "Step 1..."},
        })
        kwargs["on_update"]({
            "sessionUpdate": "agent_thought_chunk",
            "content": {"type": "text", "text": "Step 2..."},
        })
        kwargs["on_update"]({
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "Checking config."},
        })
        # ACP-native tool call + update.
        kwargs["on_update"]({
            "sessionUpdate": "tool_call",
            "toolCallId": "tc-1",
            "title": "Read config.py",
            "kind": "read",
            "status": "in_progress",
            "rawInput": {"path": "config.py"},
        })
        kwargs["on_update"]({
            "sessionUpdate": "tool_call_update",
            "toolCallId": "tc-1",
            "status": "completed",
            "content": [{"type": "content", "content": {"type": "text", "text": "KEY=123"}}],
        })
        # ArgusAI MCP bridge tool call followed by a titleless update — must NOT duplicate.
        kwargs["on_update"]({
            "sessionUpdate": "tool_call",
            "toolCallId": "tc-mcp",
            "title": "mcp__argusai_tools__sandbox_list_files",
            "status": "in_progress",
        })
        kwargs["on_update"]({
            "sessionUpdate": "tool_call_update",
            "toolCallId": "tc-mcp",
            "status": "completed",
            "rawOutput": "[]",
        })
        # Final answer after tools triggers a new segment bubble.
        kwargs["on_update"]({
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "Found KEY=123."},
        })
        return _acp_result(text="Checking config.Found KEY=123.")

    monkeypatch.setattr("argusai.core.agent_runtimes.run_acp_turn", _run)
    result = api._run_acp_assistant_turn(
        {"session_id": "sess-acp", "message": "Inspect config"},
        on_status=statuses.append,
        on_segment=segments_started.append,
        on_block=streamed_blocks.append,
    )

    assert result["ok"] is True
    assert statuses.count("Fake ACP 正在思考...") == 1
    assert "正在执行工具：Read config.py" in statuses
    assert not any("sandbox_list_files" in s for s in statuses)
    assert segments_started == [1]

    tool_traces = [b for b in streamed_blocks if b.get("type") == "tool_trace"]
    assert len(tool_traces) == 1
    assert tool_traces[0]["name"] == "Read config.py"
    assert tool_traces[0]["ok"] is True
    assert tool_traces[0]["result"]["status"] == "completed"
    assert tool_traces[0]["arguments"] == {"path": "config.py"}
    assert tool_traces[0]["result"]["output"] == "KEY=123"

    assistant_msgs = [m for m in session.history if m.role == "assistant"]
    assert len(assistant_msgs) == 2
    assert assistant_msgs[0].content == "Checking config."
    assert len([b for b in assistant_msgs[0].blocks if b.get("type") == "tool_trace"]) == 1
    assert assistant_msgs[1].content == "Found KEY=123."


def test_acp_turn_records_usage_and_context_without_leaking_native_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    native_ep = SimpleNamespace(
        name="NativeEP",
        model="gpt-5",
        enabled=True,
        context_window=128000,
    )
    api, session = _setup_acp_session(tmp_path, endpoints=[native_ep])

    # Turn 1: ACP reports neither usage nor context_window -> must NOT fall back to 128000.
    async def _run_empty(_runtime, _binding, **_kwargs):
        return _acp_result(text="No telemetry", usage={}, context_used=0, context_window=0)

    monkeypatch.setattr("argusai.core.agent_runtimes.run_acp_turn", _run_empty)
    r1 = api._run_acp_assistant_turn({"session_id": "sess-acp", "message": "hi"})
    assert r1["ok"] is True
    assert r1["context_window"] == 0
    assert api._session_prompt_context(session)["context_window"] == 0

    # Turn 2: ACP reports real usage + context window -> recorded & persisted.
    async def _run_with_usage(_runtime, _binding, **_kwargs):
        return _acp_result(
            text="With telemetry",
            usage={
                "input_tokens": 1200,
                "output_tokens": 300,
                "cache_hit_tokens": 400,
                "cache_miss_tokens": 800,
                "cache_write_tokens": 0,
                "reasoning_tokens": 100,
                "reply_tokens": 200,
                "calls": 1,
            },
            context_used=1500,
            context_window=200000,
        )

    monkeypatch.setattr("argusai.core.agent_runtimes.run_acp_turn", _run_with_usage)
    r2 = api._run_acp_assistant_turn({"session_id": "sess-acp", "message": "analyze"})
    assert r2["ok"] is True
    assert r2["context_window"] == 200000
    assert r2["prompt_tokens"] == 1500
    assert r2["token_usage"]["input_tokens"] == 1200
    assert r2["token_usage"]["output_tokens"] == 300
    assert r2["token_usage"]["calls"] == 1

    restored = AssistantSession.from_dict(session.to_dict(), session.registry)
    assert restored.acp_context_used == 1500
    assert restored.acp_context_window == 200000
    assert api._session_prompt_context(restored) == {
        "prompt_tokens": 1500,
        "prompt_bytes": 6000,
        "context_window": 200000,
    }


def test_set_assistant_thinking_syncs_acp_config_options(tmp_path: Path) -> None:
    api, session = _setup_acp_session(
        tmp_path,
        runtime_overrides={
            "acp_config": {"thought_level": "medium"},
            "acp_config_options": [
                {
                    "id": "thought_level",
                    "name": "Reasoning Effort",
                    "type": "select",
                    "category": "thought_level",
                    "current_value": "medium",
                    "options": [
                        {"value": "low", "name": "Low"},
                        {"value": "medium", "name": "Medium"},
                        {"value": "high", "name": "High"},
                        {"value": "extra_high", "name": "Extra High"},
                    ],
                }
            ],
        },
    )

    res = api.set_assistant_thinking("sess-acp", True, "extra_high")
    assert res["ok"] is True
    assert res["acp_thinking_synced"] is True
    assert session.runtime_binding.acp_config["thought_level"] == "extra_high"
    assert session.runtime_binding.acp_config_options[0]["current_value"] == "extra_high"

    # Boolean thinking option
    session.runtime_binding = normalize_session_runtime_binding({
        "runtime_id": "fake-acp",
        "locked": True,
        "acp_config": {"thinking": True},
        "acp_config_options": [
            {
                "id": "thinking",
                "name": "Thinking",
                "type": "boolean",
                "category": "thinking",
                "current_value": True,
            }
        ],
    })
    res_bool = api.set_assistant_thinking("sess-acp", False)
    assert res_bool["ok"] is True
    assert res_bool["acp_thinking_synced"] is True
    assert session.runtime_binding.acp_config["thinking"] is False
    assert session.runtime_binding.acp_config_options[0]["current_value"] is False


def test_save_assistant_context_resets_acp_remote_session_id(tmp_path: Path) -> None:
    api, session = _setup_acp_session(
        tmp_path,
        runtime_overrides={
            "acp_session_id": "remote-stale",
            "acp_host_context": {"session_id": "remote-stale", "instruction_hash": "abc"},
        },
    )
    session.acp_context_used = 4200
    session.history = [
        ChatMessage(role="user", content="Old prompt", timestamp=1),
        ChatMessage(role="assistant", content="Old reply", timestamp=2),
    ]
    api._save_session(api._session_path("sess-acp"), session, "ACP Test")

    res = api.save_assistant_context(
        "sess-acp",
        [{"role": "user", "content": "Edited prompt"}],
    )
    assert res["ok"] is True
    assert session.runtime_binding.acp_session_id == ""
    assert session.runtime_binding.acp_host_context == {}
    assert session.acp_context_used == 0

    persisted = json.loads(api._session_path("sess-acp").read_text(encoding="utf-8"))
    assert persisted["runtime"].get("acp_session_id", "") == ""
    assert persisted["runtime"].get("acp_host_context", {}) == {}


def test_cli_cards_render_todo_list_supports_todos_and_legacy_items() -> None:
    console_new = Console(record=True, width=100)
    print_ui_card(
        {
            "type": "todo_list",
            "todos": [{"content": "Check auth", "status": "completed"}],
        },
        console=console_new,
    )
    console_legacy = Console(record=True, width=100)
    print_ui_card(
        {
            "type": "todo_list",
            "items": [{"content": "Legacy task", "status": "in_progress"}],
        },
        console=console_legacy,
    )
    assert "Check auth" in console_new.export_text()
    assert "Legacy task" in console_legacy.export_text()


def test_acp_usage_and_thinking_config_helpers() -> None:
    from argusai.core.agent_runtimes.acp_config import resolve_thinking_config_patch
    from argusai.core.agent_runtimes.acp_turn import _normalize_acp_usage

    assert _normalize_acp_usage(None) == {}
    assert _normalize_acp_usage({}) == {}
    normalized = _normalize_acp_usage({
        "inputTokens": 1000,
        "outputTokens": 400,
        "cachedReadTokens": 250,
        "cachedWriteTokens": 50,
        "thoughtTokens": 120,
    })
    assert normalized == {
        "input_tokens": 1000,
        "output_tokens": 400,
        "cache_hit_tokens": 250,
        "cache_write_tokens": 50,
        "cache_miss_tokens": 700,
        "reasoning_tokens": 120,
        "reply_tokens": 280,
    }

    select_options = [
        {
            "id": "reasoning_effort",
            "name": "Reasoning Effort",
            "type": "select",
            "category": "thought_level",
            "current_value": "medium",
            "options": [
                {"value": "none", "name": "None"},
                {"value": "low", "name": "Low"},
                {"value": "high", "name": "High"},
            ],
        }
    ]
    assert resolve_thinking_config_patch(
        select_options, thinking_enabled=False, thinking_effort="high"
    ) == {"reasoning_effort": "none"}
    assert resolve_thinking_config_patch(
        select_options, thinking_enabled=True, thinking_effort="xhigh"
    ) == {"reasoning_effort": "high"}
    assert resolve_thinking_config_patch([], thinking_enabled=True, thinking_effort="high") == {}


def _run_node(script: str) -> None:
    proc = subprocess.run(
        [NODE, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert proc.returncode == 0, f"Node harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


@pytest.mark.skipif(not NODE or not VUE.exists(), reason="Node and Vue are required")
def test_assistant_card_decision_and_todo_compat() -> None:
    script = f"""
import assert from 'node:assert/strict';
import {{ readFileSync }} from 'node:fs';
import {{ computed, reactive }} from {json.dumps(VUE.as_uri())};

const source = readFileSync({json.dumps(str(CARD))}, 'utf8');
function extract(name) {{
  const match = new RegExp('^const ' + name + '\\\\s*=', 'm').exec(source);
  assert.ok(match, 'missing ' + name);
  const tail = source.slice(match.index + match[0].length);
  const end = /^(?:(?:async )?function |const |let |watch\\(|<\\/script>)/m.exec(tail);
  return source.slice(match.index, end ? match.index + match[0].length + end.index : source.length);
}}

const props = reactive({{ block: {{}}, decision: '' }});
const code = [extract('decisionTone'), extract('decisionLabel'), extract('todoItems')].join('\\n');
const ctx = new Function('services', 'with (services) {{\\n' + code + '\\nreturn {{ decisionTone, decisionLabel, todoItems }};\\n}}')({{
  computed,
  props,
  t: key => key,
}});

props.block = {{ type: 'confirm', external_confirmation: true }};
props.decision = 'allow_session';
assert.equal(ctx.decisionTone.value, 'allow');
assert.equal(ctx.decisionLabel.value, 'assistantCard.decision.allowedSessionResolved');

props.decision = 'allow';
assert.equal(ctx.decisionTone.value, 'allow');
assert.equal(ctx.decisionLabel.value, 'assistantCard.decision.allowedResolved');

props.decision = 'deny';
assert.equal(ctx.decisionTone.value, 'deny');
assert.equal(ctx.decisionLabel.value, 'assistantCard.decision.deniedResolved');

props.block = {{ type: 'confirm', external_confirmation: false }};
props.decision = 'allow_session';
assert.equal(ctx.decisionLabel.value, 'assistantCard.decision.allowedSessionWaiting');

props.block = {{ type: 'todo_list', todos: [{{ content: 'A', status: 'pending' }}] }};
assert.deepEqual(ctx.todoItems.value, [{{ content: 'A', status: 'pending' }}]);
props.block = {{ type: 'todo_list', items: [{{ content: 'B', status: 'completed' }}] }};
assert.deepEqual(ctx.todoItems.value, [{{ content: 'B', status: 'completed' }}]);
"""
    _run_node(script)


@pytest.mark.skipif(not NODE or not VUE.exists(), reason="Node and Vue are required")
def test_assistant_panel_acp_ui_parity_helpers() -> None:
    script = f"""
import assert from 'node:assert/strict';
import {{ readFileSync }} from 'node:fs';
import {{ computed, reactive, ref }} from {json.dumps(VUE.as_uri())};

const source = readFileSync({json.dumps(str(PANEL))}, 'utf8');
function extract(name, variable = false) {{
  const prefix = variable ? '(?:const|let) ' : '(?:async )?function ';
  const suffix = variable ? '\\\\s*=' : '\\\\(';
  const match = new RegExp('^' + prefix + name + suffix, 'm').exec(source);
  assert.ok(match, 'missing ' + name);
  const tail = source.slice(match.index + match[0].length);
  const end = /^(?:(?:async )?function |const |let |watch\\()/m.exec(tail);
  return source.slice(match.index, end ? match.index + match[0].length + end.index : source.length);
}}

const activeTab = ref(reactive({{
  runtime: {{ runtime_id: 'codex-local', workspace_mode: 'project', project_dir: '/repo/demo', acp_config: {{}}, acp_config_options: [] }},
  runtimePending: false,
  contextWindow: 0,
  promptTokens: 500,
  promptBytes: 2000,
  thinkingEnabled: false,
  thinkingEffort: 'high',
}}));
const sessionRuntime = computed(() => activeTab.value?.runtime);
const isAcpSession = computed(() => Boolean(sessionRuntime.value?.runtime_id) && sessionRuntime.value.runtime_id !== 'argusai-native');
const agentRuntimeInventory = ref([{{ id: 'codex-local', name: 'Codex' }}]);
const thinkingEnabled = computed(() => activeTab.value.thinkingEnabled);
const thinkingEffort = computed(() => activeTab.value.thinkingEffort);

const parts = [
  extract('formatRuntimeDisplayName'),
  extract('activeRuntimeChip', true),
  extract('THINKING_EFFORTS', true),
  extract('ACP_THINKING_KEYS', true),
  extract('ACP_THINKING_OFF_VALUES', true),
  extract('normalizeThinkingEffort'),
  extract('isThinkingAcpOption'),
  extract('acpThinkingOption', true),
  extract('thinkingAvailable', true),
  extract('activeAcpThinkingValue', true),
  extract('thinkingIsActive', true),
  extract('thinkingEffortOptions', true),
  extract('thinkingMenuSteps', true),
  extract('thinkingEffortLabel', true),
  extract('thinkingControlTitle', true),
  extract('thinkingSliderIndex', true),
  extract('isThinkingStepActive'),
  extract('visibleBlocks'),
  extract('contextUsage', true),
  extract('buildTokenUsageView'),
];

const ui = new Function('services', 'with (services) {{\\n' + parts.join('\\n') + `
return {{
  formatRuntimeDisplayName, activeRuntimeChip, isThinkingAcpOption,
  acpThinkingOption, thinkingAvailable, activeAcpThinkingValue, thinkingIsActive,
  thinkingMenuSteps, thinkingControlTitle, isThinkingStepActive,
  visibleBlocks, contextUsage, buildTokenUsageView,
}};
}}`)({{
  computed, ref, activeTab, sessionRuntime, isAcpSession, agentRuntimeInventory,
  thinkingEnabled, thinkingEffort,
  DEFAULT_CONTEXT_WINDOW: 128000,
  CONTEXT_RING_C: 56.5,
  estimateStreamingExtraTokens: () => 0,
  formatTokenCount: n => String(n),
  pathDisplayName: p => p.split('/').pop(),
  isPendingUserDecisionBlock: () => false,
  visibleMessageText: () => '',
  fileResourceSignature: () => '',
  isGenericEmptyDataTable: () => false,
  isDuplicateDataTable: () => false,
  isDuplicateStructuredCard: () => false,
  t: (key, params) => params ? `${{key}}:${{JSON.stringify(params)}}` : key,
}});

// 1. visibleBlocks filters legacy ACP runtime_trace but keeps native runtime_trace & ACP tool_trace.
const filtered = ui.visibleBlocks({{
  blocks: [
    {{ type: 'runtime_trace', runtime: 'acp', runtime_id: 'codex-local' }},
    {{ type: 'runtime_trace', runtime: 'native', request_count: 1 }},
    {{ type: 'tool_trace', runtime: 'acp', name: 'Read file' }},
  ],
}});
assert.deepEqual(filtered.map(b => `${{b.type}}:${{b.runtime}}`), ['runtime_trace:native', 'tool_trace:acp']);

// 2. activeRuntimeChip reflects ACP name + project dir, and is null for native sandbox.
assert.equal(ui.activeRuntimeChip.value.isAcp, true);
assert.equal(ui.activeRuntimeChip.value.label, 'Codex · demo');

// 3. ACP without thinking option disables thinking cleanly.
assert.equal(ui.thinkingAvailable.value, false);
assert.equal(ui.thinkingIsActive.value, false);
assert.equal(ui.thinkingControlTitle.value, 'assistant.thinkingUnavailableAcp');

// 4. ACP with thinking option exposes real steps and tracks active value.
activeTab.value.runtime.acp_config_options = [{{
  id: 'thought_level',
  name: 'Reasoning',
  type: 'select',
  category: 'thought_level',
  current_value: 'high',
  options: [{{ value: 'off', name: 'Off' }}, {{ value: 'high', name: 'High' }}],
}}];
assert.equal(ui.thinkingAvailable.value, true);
assert.equal(ui.thinkingIsActive.value, true);
assert.deepEqual(ui.thinkingMenuSteps.value, [{{ value: 'off', label: 'Off' }}, {{ value: 'high', label: 'High' }}]);
assert.equal(ui.isThinkingStepActive('high'), true);
activeTab.value.runtime.acp_config = {{ thought_level: 'off' }};
assert.equal(ui.thinkingIsActive.value, false);

// 5. contextUsage does not fabricate 128K window for ACP when unknown, but displays real ACP window when reported.
assert.equal(ui.contextUsage.value.unknownWindow, true);
assert.equal(ui.contextUsage.value.window, 0);
assert.equal(ui.contextUsage.value.percentLabel, '—');
activeTab.value.contextWindow = 200000;
assert.equal(ui.contextUsage.value.unknownWindow, false);
assert.equal(ui.contextUsage.value.window, 200000);

// 6. buildTokenUsageView returns null for all-zero usage, and view object when populated.
assert.equal(ui.buildTokenUsageView({{ calls: 0, input_tokens: 0, output_tokens: 0 }}), null);
assert.equal(ui.buildTokenUsageView({{ calls: 1, input_tokens: 100, output_tokens: 50 }}).total, 150);

// 7. Native sandbox falls back to DEFAULT_CONTEXT_WINDOW and hides runtime chip.
activeTab.value.runtime = {{ runtime_id: 'argusai-native', workspace_mode: 'sandbox', project_dir: '' }};
activeTab.value.contextWindow = 0;
assert.equal(ui.activeRuntimeChip.value, null);
assert.equal(ui.contextUsage.value.unknownWindow, false);
assert.equal(ui.contextUsage.value.window, 128000);
"""
    _run_node(script)

"""ToolRegistry dispatch behaviour."""

from __future__ import annotations

import asyncio

from argusai.core.assistant.tools import ToolRegistry, unknown_tool_result


def test_dispatch_unknown_tool_returns_structured_error() -> None:
    registry = ToolRegistry()
    registry.register("extract_strings", "Extract strings from a file.", {}, lambda **kwargs: {"ok": True})
    registry.register(
        "reverse_artifact_copy_to",
        "Copy reverse artifact.",
        {},
        lambda **kwargs: {"ok": True},
    )

    out = asyncio.run(registry.dispatch("reverse_artifact_extract_strings", {}))

    assert out["ok"] is False
    assert out.get("do_not_retry") is True
    assert "Unknown tool" in out["error"]
    assert out["unknown_tool"] == "reverse_artifact_extract_strings"
    assert "extract_strings" in out.get("suggestions") or "reverse_artifact_copy_to" in out.get("suggestions")
    assert out["next_step"] in out.get("suggestions") or out["next_step"] == "tool_search"


def test_unknown_tool_result_shape() -> None:
    registry = ToolRegistry()
    registry.register("android_apktool_decode", "Decode APK.", {}, lambda **kwargs: {"ok": True})

    out = unknown_tool_result(registry, "not_a_real_tool_xyz")

    assert out["ok"] is False
    assert out["unknown_tool"] == "not_a_real_tool_xyz"
    assert out["next_step"] in out.get("suggestions") or out["next_step"] == "tool_search"
    assert "invoke_catalogue_tool" in out["suggested_fix"]


def test_dispatch_rejects_missing_required_arguments() -> None:
    called = False

    def run(**kwargs):
        nonlocal called
        called = True
        return {"ok": True}

    registry = ToolRegistry()
    registry.register(
        "run_shell_snippet",
        "Run shell.",
        {"script": {"type": "string"}},
        run,
        required=["script"],
    )

    out = asyncio.run(registry.dispatch("run_shell_snippet", {}))

    assert out["ok"] is False
    assert out["error_code"] == "invalid_arguments"
    assert out["missing_arguments"] == ["script"]
    assert called is False


def test_dispatch_rejects_blank_snippet_body() -> None:
    registry = ToolRegistry()
    registry.register(
        "run_python_snippet",
        "Run Python.",
        {"code": {"type": "string"}},
        lambda **kwargs: {"ok": True},
        required=["code"],
    )

    out = asyncio.run(registry.dispatch("run_python_snippet", {"code": " \n\t"}))

    assert out["ok"] is False
    assert out["error_code"] == "invalid_arguments"
    assert out["empty_arguments"] == ["code"]


def test_dispatch_normalizes_aliases_and_unwraps_nested_arguments() -> None:
    from argusai.core.assistant.tools import INVOKE_CATALOGUE_TOOL, resolve_session_tool_call

    seen: list[tuple[str, dict]] = []
    registry = ToolRegistry()
    registry.register("run_shell_snippet", "Shell.", {"script": {"type": "string"}}, lambda **kw: (seen.append(("shell", kw)) or {"ok": True}), required=["script"])
    registry.register("run_python_snippet", "Py.", {"code": {"type": "string"}}, lambda **kw: (seen.append(("py", kw)) or {"ok": True}), required=["code"])
    registry.register("patch_text_file", "Patch.", {"path": {"type": "string"}, "old_string": {"type": "string"}, "new_string": {"type": "string"}}, lambda **kw: (seen.append(("patch", kw)) or {"ok": True}), required=["path", "old_string", "new_string"])
    registry.register("sandbox_write_file", "Write.", {"path": {"type": "string"}, "content": {"type": "string"}}, lambda **kw: (seen.append(("write", kw)) or {"ok": True}), required=["path", "content"])
    registry.register("read_text_file", "Read.", {"path": {"type": "string"}}, lambda **kw: (seen.append(("read", kw)) or {"ok": True}), required=["path"])
    registry.register("stat_text_file", "Stat.", {"path": {"type": "string"}}, lambda **kw: (seen.append(("stat", kw)) or {"ok": True}), required=["path"])

    assert asyncio.run(registry.dispatch("run_shell_snippet", {"command": "echo 1"}))["ok"] is True
    assert asyncio.run(registry.dispatch("run_shell_snippet", {"code": "echo 2"}))["ok"] is True
    assert asyncio.run(registry.dispatch("run_shell_snippet", {"cmd": "echo 3"}))["ok"] is True
    assert asyncio.run(registry.dispatch("run_python_snippet", {"script": "print(1)"}))["ok"] is True
    assert asyncio.run(registry.dispatch("patch_text_file", {"file_path": "a.py", "oldString": "a", "newString": "b"}))["ok"] is True
    assert asyncio.run(registry.dispatch("sandbox_write_file", {"filename": "b.py", "content": "x"}))["ok"] is True
    assert asyncio.run(registry.dispatch("read_text_file", {"arguments": {"file_path": "c.py"}}))["ok"] is True
    assert asyncio.run(registry.dispatch("stat_text_file", {"file_path": "d.py"}))["ok"] is True

    assert seen[0][1]["script"] == "echo 1"
    assert seen[1][1]["script"] == "echo 2"
    assert seen[2][1]["script"] == "echo 3"
    assert seen[3][1]["code"] == "print(1)"
    assert seen[4][1] == {"path": "a.py", "old_string": "a", "new_string": "b"}
    assert seen[5][1] == {"path": "b.py", "content": "x"}
    assert seen[6][1] == {"path": "c.py"}
    assert seen[7][1] == {"path": "d.py"}

    # Canonical key is never overwritten by an alias when already supplied.
    asyncio.run(registry.dispatch("run_shell_snippet", {"script": "canonical", "command": "alias"}))
    assert seen[-1][1]["script"] == "canonical"

    # invoke_catalogue_tool also applies alias normalization via resolve_session_tool_call.
    import json
    name, args = resolve_session_tool_call({
        "id": "1",
        "type": "function",
        "function": {
            "name": INVOKE_CATALOGUE_TOOL,
            "arguments": json.dumps({
                "name": "patch_text_file",
                "arguments": {"file_path": "x.py", "old": "1", "new": "2"},
            }),
        },
    })
    assert name == "patch_text_file"
    assert args == {"path": "x.py", "old_string": "1", "new_string": "2"}


def test_dispatch_missing_required_includes_expected_parameters() -> None:
    registry = ToolRegistry()
    registry.register(
        "run_shell_snippet",
        "Run shell.",
        {"script": {"type": "string"}, "timeout_seconds": {"type": "integer"}},
        lambda **kwargs: {"ok": True},
        required=["script"],
    )
    out = asyncio.run(registry.dispatch("run_shell_snippet", {}))
    assert out["ok"] is False
    assert out["error_code"] == "invalid_arguments"
    assert out["missing_arguments"] == ["script"]
    assert out["expected_parameters"]["required"] == ["script"]
    assert out["expected_parameters"]["properties"]["script"] == "string"
    assert out["expected_parameters"]["properties"]["timeout_seconds"] == "integer"


def test_artifact_read_accepts_artifact_ref_and_session_case_fallback(tmp_path) -> None:
    from types import SimpleNamespace
    from argusai.core.assistant.session import AssistantSession
    from argusai.core.assistant.tools import build_tool_registry
    from argusai.core.tools.case_mcp import artifact_read
    from argusai.core.workspace.cases import CaseStore

    store = CaseStore(tmp_path / "cases")
    case = store.create_case(title="Demo case")
    art = store.add_artifact(case["id"], kind="response", title="resp", content="secret-body", filename="r.txt")

    api = SimpleNamespace(settings_mgr=SimpleNamespace(get=lambda: SimpleNamespace(data_root=str(tmp_path))))
    session = AssistantSession(registry=build_tool_registry(api, session_id="s1"))
    session.current_case_id = case["id"]

    # Direct call with artifact_ref + _session fallback for case_id
    out1 = artifact_read(api, artifact_ref=art["id"], _session=session)
    assert out1["ok"] is True
    assert out1["case_id"] == case["id"]
    assert "secret-body" in out1["content"]

    # Via AssistantSession._dispatch_tool with artifact_refs=[...] and no case_id
    out2 = asyncio.run(session._dispatch_tool("artifact_read", {"artifact_refs": [art["id"]]}))
    assert out2["ok"] is True
    assert out2["case_id"] == case["id"]
    assert "secret-body" in out2["content"]

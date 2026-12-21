"""Headless unit tests for argusai.core.assistant.team_room."""

from __future__ import annotations

import subprocess
import sys

import pytest

from argusai.core.assistant.team_room import (
    LEAD_SESSION_PREFIX,
    TEAM_CHAT_LIMIT,
    TEAM_EVENTS_LIMIT,
    TEAM_ID_RE,
    TEAM_MSG_CONTENT_LIMIT,
    TEAM_REPLY_SCOPE_LIMIT,
    TEAM_ROOM_MAX_HOPS,
    TeamRoomStore,
    _GROUP_MSG_MARKERS,
    _PRIVATE_MSG_MARKER,
    is_bare_cancel_notice,
    lead_session_id,
    parse_team_mentions,
    validate_team_id,
)


def test_team_room_module_has_no_gui_or_webview_imports() -> None:
    code = (
        "import sys; "
        "import argusai.core.assistant.team_room; "
        "bad = [m for m in sys.modules if m.startswith('argusai.gui') or m == 'webview' or m.startswith('webview.')]; "
        "assert not bad, f'unexpected UI imports: {bad}'"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr or result.stdout


def test_constants_and_id_validation() -> None:
    assert LEAD_SESSION_PREFIX == "team-"
    assert TEAM_CHAT_LIMIT == 1000
    assert TEAM_MSG_CONTENT_LIMIT == 24000
    assert TEAM_ROOM_MAX_HOPS == 4
    assert _PRIVATE_MSG_MARKER == "[Private message addressed only to you. Reply.]"
    assert len(_GROUP_MSG_MARKERS) == 3
    assert TEAM_ID_RE.fullmatch("deadbeef")
    assert validate_team_id("  DEADBEEF01  ") == "deadbeef01"
    assert lead_session_id("DEADBEEF") == "team-deadbeef"
    for bad in ("", "short", "../etc", "deadbeef/../../x", "zzzzzzzz"):
        with pytest.raises(ValueError):
            validate_team_id(bad)


def test_store_crud_and_atomic_write(tmp_path) -> None:
    store = TeamRoomStore(tmp_path / "_teams")
    with pytest.raises(ValueError):
        store.create_team("")
    with pytest.raises(FileNotFoundError):
        store.load_meta("deadbeef")

    created = store.create_team("  Recon  ", "  map surface  ")
    tid = created["team_id"]
    path = store.team_path(tid)
    assert path.exists()
    assert list(path.parent.glob("*.tmp")) == []
    assert store.list_team_ids() == [tid]

    loaded = store.load_meta(tid)
    assert loaded["name"] == "Recon"
    assert loaded["objective"] == "map surface"
    assert loaded["messages"] == []
    assert loaded["member_cursors"] == {}

    updated = store.update_meta(tid, {"name": "Squad", "objective": "deep audit", "greenlight": True})
    assert updated["name"] == "Squad"
    assert updated["objective"] == "deep audit"
    assert updated["greenlight"] is True

    # Blank name update preserves the existing name.
    updated_blank = store.update_meta(tid, {"name": "   "})
    assert updated_blank["name"] == "Squad"

    assert store.delete_team_file(tid) is True
    assert store.delete_team_file(tid) is False
    assert store.list_team_ids() == []


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("@allocation is not a mention", set()),
        ("Contact foo@analyst.com for details", set()),
        ("user@@analyst should not match", set()),
        ("@analyst-2 please check", {"hyphen-role"}),
        ("@analyst expert please check", {"spaced-role"}),
        ("@analyst，请核验证据。", {"short-role", "dup-role"}),
        ("(@ANALYST): inspect", {"short-role", "dup-role"}),
        ("（@中文·分析员），请核验证据。", {"chinese-role"}),
        ("@coordinator self-ping", set()),
        ("@all please review", "all"),
        ("@everyone check", "all"),
        ("@全体成员 请检查", "all"),
        ("@全体 请检查", "all"),
        ("@全员 请检查", "all"),
    ],
)
def test_parse_team_mentions(message, expected) -> None:
    roster = [
        {"agent_id": "sender", "role": "coordinator"},
        {"agent_id": "short-role", "role": "analyst"},
        {"agent_id": "dup-role", "role": "analyst"},
        {"agent_id": "hyphen-role", "role": "analyst-2"},
        {"agent_id": "spaced-role", "role": "analyst expert"},
        {"agent_id": "chinese-role", "role": "中文·分析员"},
    ]
    targets = parse_team_mentions(message, roster, "sender")
    if expected == "all":
        expected = {item["agent_id"] for item in roster if item["agent_id"] != "sender"}
    assert set(targets) == expected
    assert len(targets) == len(set(targets))


def test_append_message_truncation_attachments_and_ring_cap(tmp_path) -> None:
    store = TeamRoomStore(tmp_path)
    tid = store.create_team("Audit")["team_id"]
    long_body = "A" * (TEAM_MSG_CONTENT_LIMIT + 500)
    entry = store.append_message(
        tid,
        content=long_body,
        target_agent_ids=["a1"],
        target_roles=["recon"],
        attachments=[{"name": "scope.txt", "type": "file", "mime": "text/plain", "size": 5, "data_base64": "secret"}],
        turn_id="turn-1",
        message_id="msg-1",
    )
    assert len(entry["content"]) == TEAM_MSG_CONTENT_LIMIT
    assert entry["sequence"] == 1
    assert entry["attachments"] == [{"name": "scope.txt", "type": "file", "mime": "text/plain", "size": 5}]
    assert entry["turn_id"] == "turn-1"
    assert entry["message_id"] == "msg-1"

    for i in range(TEAM_CHAT_LIMIT + 15):
        store.append_message(tid, content=f"m-{i}", target_agent_ids=[], target_roles=[])
    stored = store.load_meta(tid)["messages"]
    assert len(stored) == TEAM_CHAT_LIMIT
    assert stored[0]["content"] == "m-15"
    assert stored[-1]["content"] == f"m-{TEAM_CHAT_LIMIT + 14}"
    assert stored[-1]["sequence"] == TEAM_CHAT_LIMIT + 16


def test_reply_scope_queue_fifo_legacy_string_discard_and_cap(tmp_path) -> None:
    store = TeamRoomStore(tmp_path)
    tid = store.create_team("Audit")["team_id"]

    assert store.pop_reply_scope(tid, "a1") is None
    store.push_reply_scope(tid, "a1", "group")
    store.push_reply_scope(tid, "a1", "private")
    store.push_reply_scope(tid, "a1", "group")
    store.discard_reply_scope(tid, "a1", "private")
    assert store.pop_reply_scope(tid, "a1") == "group"
    assert store.pop_reply_scope(tid, "a1") == "group"
    assert store.pop_reply_scope(tid, "a1") is None
    assert "a1" not in (store.load_meta(tid).get("member_reply_scopes") or {})

    # Legacy single-string format migrates cleanly.
    meta = store.load_meta(tid)
    meta["member_reply_scopes"] = {"legacy": "private"}
    store.save_meta(tid, meta)
    assert store.pop_reply_scope(tid, "legacy") == "private"
    assert "legacy" not in (store.load_meta(tid).get("member_reply_scopes") or {})

    # Queue is capped to TEAM_REPLY_SCOPE_LIMIT newest entries.
    for idx in range(TEAM_REPLY_SCOPE_LIMIT + 3):
        store.push_reply_scope(tid, "cap", "private" if idx >= 3 else "group")
    popped = [store.pop_reply_scope(tid, "cap") for _ in range(TEAM_REPLY_SCOPE_LIMIT + 1)]
    assert popped == ["private"] * TEAM_REPLY_SCOPE_LIMIT + [None]


def test_cursors_room_context_and_turn_refs(tmp_path) -> None:
    store = TeamRoomStore(tmp_path)
    tid = store.create_team("Audit")["team_id"]
    m1 = store.append_message(tid, content="public leader note", target_agent_ids=[], target_roles=[])
    store.append_message(
        tid,
        content="secret for a1",
        target_agent_ids=["a1"],
        target_roles=["recon"],
        visibility="private",
        participant_agent_ids=["a1"],
    )
    m3 = store.append_message(
        tid,
        content="peer follow-up",
        target_agent_ids=[],
        target_roles=[],
        sender="member",
        sender_agent_id="a1",
        sender_role="recon",
    )
    store.append_message(tid, content="future note", target_agent_ids=[], target_roles=[])

    # Non-consuming read does not advance cursor.
    ctx_a2, prev = store.build_room_context(tid, "a2", through_sequence=m3["sequence"], consume=False)
    assert prev == 0
    assert "public leader note" in ctx_a2
    assert "secret for a1" not in ctx_a2
    assert "peer follow-up" in ctx_a2
    assert "future note" not in ctx_a2
    assert store.load_meta(tid)["member_cursors"] == {}

    # build_member_turn_context stops at input_refs and excludes the ref body.
    turn_ctx = store.build_member_turn_context(tid, "a2", input_refs=[m3["id"]])
    assert "public leader note" in turn_ctx
    assert "peer follow-up" not in turn_ctx
    assert "future note" not in turn_ctx
    assert store.load_meta(tid)["member_cursors"]["a2"] == m3["sequence"]

    # Missing ref returns "" without advancing cursor.
    assert store.build_member_turn_context(tid, "a3", input_refs=["missing-ref"]) == ""
    assert "a3" not in store.load_meta(tid)["member_cursors"]

    # Cursor monotonicity and conditional rollback.
    store.set_cursor(tid, "a2", m1["sequence"])
    assert store.load_meta(tid)["member_cursors"]["a2"] == m3["sequence"]
    store.set_cursor(tid, "a2", m1["sequence"], expected_sequence=m1["sequence"])
    assert store.load_meta(tid)["member_cursors"]["a2"] == m3["sequence"]
    store.set_cursor(tid, "a2", m1["sequence"], expected_sequence=m3["sequence"])
    assert store.load_meta(tid)["member_cursors"]["a2"] == m1["sequence"]


def test_hop_counts_and_loop_capped_event(tmp_path) -> None:
    store = TeamRoomStore(tmp_path)
    tid = store.create_team("Audit")["team_id"]
    assert store.get_member_hop_count(tid, "a1") == 0
    store.set_member_hop_count(tid, ["a1", "a2"], 3)
    assert store.get_member_hop_count(tid, "a1") == 3
    assert store.get_member_hop_count(tid, "a2") == 3

    for i in range(TEAM_EVENTS_LIMIT + 5):
        store.record_loop_capped(
            tid,
            message_id=f"m-{i}",
            sender_id="a1",
            sender_role="recon",
            hop_count=TEAM_ROOM_MAX_HOPS,
            max_hops=TEAM_ROOM_MAX_HOPS,
        )
    meta = store.load_meta(tid)
    assert len(meta["events"]) == TEAM_EVENTS_LIMIT
    assert meta["events"][0]["message_id"] == "m-5"
    assert meta["events"][-1]["type"] == "team_loop_capped"
    # System loop-capped events must not re-enter member unread context.
    ctx, _prev = store.build_room_context(tid, "a2")
    assert ctx == ""


def test_get_chat_merged_long_private_activity_visibility_and_filters(tmp_path) -> None:
    store = TeamRoomStore(tmp_path)
    tid = store.create_team("Audit")["team_id"]
    secret_by_turn = "PRIV_TURN_" + ("x" * (TEAM_MSG_CONTENT_LIMIT + 600)) + "_TAIL"
    secret_by_trunc = "PRIV_TRUNC_" + ("y" * (TEAM_MSG_CONTENT_LIMIT + 600)) + "_TAIL"

    store.append_message(
        tid,
        content=secret_by_turn,
        target_agent_ids=[],
        target_roles=[],
        role="assistant",
        sender="member",
        sender_agent_id="a1",
        sender_role="recon",
        visibility="private",
        participant_agent_ids=["a1"],
        turn_id="turn-long-1",
    )
    store.append_message(
        tid,
        content=secret_by_trunc,
        target_agent_ids=[],
        target_roles=[],
        role="assistant",
        sender="member",
        sender_agent_id="a1",
        sender_role="recon",
        visibility="private",
        participant_agent_ids=["a1"],
    )
    # Fallback activity context row before transcript begins.
    store.append_message(
        tid,
        content="early private leader task",
        target_agent_ids=["a2"],
        target_roles=["analyst"],
        visibility="private",
        participant_agent_ids=["a2"],
    )
    # Force deterministic timestamps earlier than the synthetic transcript entries.
    meta = store.load_meta(tid)
    meta["messages"][0]["timestamp"] = 12.0
    meta["messages"][1]["timestamp"] = 13.0
    meta["messages"][2]["timestamp"] = 1.0
    store.save_meta(tid, meta)

    roster = [
        {"agent_id": "a1", "role": "recon"},
        {"agent_id": "a2", "role": "analyst"},
    ]
    details = {
        "a1": {
            "history": [
                {"role": "user", "content": f"{_PRIVATE_MSG_MARKER}\nrun secret", "ui_hidden": True, "timestamp": 10},
                {"role": "assistant", "content": "", "timestamp": 11, "tool_calls": [{"function": {"name": "priv_tool"}}]},
                {"role": "assistant", "content": secret_by_turn, "turn_id": "turn-long-1", "timestamp": 12},
                {"role": "assistant", "content": secret_by_trunc, "timestamp": 13},
                {"role": "assistant", "content": "ignore pass", "timestamp": 14, "tool_calls": [{"name": "team_room_pass"}]},
                {"role": "assistant", "content": "[已中止] 已取消当前助手运行。", "timestamp": 15},
                {"role": "user", "content": f"{_GROUP_MSG_MARKERS[0]} public]\nrun pub", "ui_hidden": True, "timestamp": 20},
                {"role": "assistant", "content": "", "timestamp": 21, "tool_calls": [{"function": {"name": "pub_tool"}}]},
                {"role": "assistant", "content": "public reply", "timestamp": 22},
            ],
        },
        "a2": {
            "history": [
                {"role": "assistant", "content": "", "timestamp": 5, "tool_calls": [{"function": {"name": "fallback_priv"}}]},
            ],
        },
    }

    assert is_bare_cancel_notice("[已中止] 已取消当前助手运行。")
    assert not is_bare_cancel_notice("[已中止] partial finding")

    chat = store.get_chat_merged(tid, roster, details)
    assert chat["ok"] is True
    assert chat["member_count"] == 2

    priv_turn_rows = [r for r in chat["messages"] if "PRIV_TURN_" in str(r.get("content") or "")]
    priv_trunc_rows = [r for r in chat["messages"] if "PRIV_TRUNC_" in str(r.get("content") or "")]
    assert len(priv_turn_rows) == 1
    assert priv_turn_rows[0]["visibility"] == "private"
    assert priv_turn_rows[0]["participant_agent_ids"] == ["a1"]
    assert len(priv_trunc_rows) == 1
    assert priv_trunc_rows[0]["visibility"] == "private"
    assert priv_trunc_rows[0]["participant_agent_ids"] == ["a1"]

    activities = {r["tool_names"][0]: r for r in chat["messages"] if r["type"] == "activity"}
    assert activities["priv_tool"]["visibility"] == "private"
    assert activities["priv_tool"]["participant_agent_ids"] == ["a1"]
    assert activities["pub_tool"]["visibility"] == "group"
    assert activities["pub_tool"]["participant_agent_ids"] == []
    assert activities["fallback_priv"]["visibility"] == "private"
    assert activities["fallback_priv"]["participant_agent_ids"] == ["a2"]

    blob = "\n".join(str(r.get("content") or "") for r in chat["messages"])
    assert "ignore pass" not in blob
    assert "已取消当前助手运行" not in blob

    # since_ts and limit
    inc = store.get_chat_merged(tid, roster, details, since_ts=21.5)
    assert [r.get("content") for r in inc["messages"]] == ["public reply"]
    limited = store.get_chat_merged(tid, roster, details, limit=2)
    assert len(limited["messages"]) == 2

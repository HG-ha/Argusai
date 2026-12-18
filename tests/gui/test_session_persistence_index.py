"""Tests for large-session persistence optimization and persistent .sessions_index.v1 cache."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

from argusai.core.assistant.messages import ChatMessage
from argusai.core.assistant.session import AssistantSession
from argusai.core.assistant.tools import build_tool_registry
from argusai.gui.assistant_sessions import AssistantSessionsMixin


class _MiniSessionsApi(AssistantSessionsMixin):
    def __init__(self, sessions_dir: Path) -> None:
        self._dir = sessions_dir
        self._dir.mkdir(parents=True, exist_ok=True)
        self.settings_mgr = SimpleNamespace(get=lambda: SimpleNamespace(
            sessions_dir=str(self._dir),
            assistant_enable_web_search=True,
            assistant_auto_approve=False,
            agent_runtimes=[],
        ))
        self._assistant_sessions: dict[str, AssistantSession] = {}
        self._assistant_running_sessions: set[str] = set()
        self._assistant_streams: dict[str, dict] = {}
        self._assistant_run_lock = threading.RLock()
        self.kb = None


def test_persistent_session_index_skips_json_reread_on_cold_list_and_checkpoint_save(
    monkeypatch, tmp_path: Path,
) -> None:
    sessions_dir = tmp_path / "sessions"
    api = _MiniSessionsApi(sessions_dir)
    reg = build_tool_registry(None)

    sess = AssistantSession(registry=reg)
    for idx in range(210):
        role = "user" if idx % 2 == 0 else "assistant"
        sess.history.append(ChatMessage(role=role, content=f"msg-{idx}-" + ("x" * 80), timestamp=1000.0 + idx))

    p = api._session_path("big-chat")
    api._save_session(p, sess, "大对话标题")
    api.update_assistant_session("big-chat", {"note": "重要逆向备注"})

    # 210 messages (>= 200 threshold) uses compact JSON formatting without indent bloat.
    raw_file = p.read_text(encoding="utf-8")
    assert "\n  " not in raw_file
    assert (sessions_dir / ".sessions_index.v1").is_file()

    # Count .json reads during subsequent checkpoint saves and cold-start list_assistant_sessions().
    orig_read_text = Path.read_text
    json_reads: list[str] = []

    def _counting_read_text(self: Path, *args, **kwargs) -> str:
        if self.suffix == ".json":
            json_reads.append(self.name)
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _counting_read_text)

    # Incremental checkpoint save with empty name="" preserves title & note WITHOUT reading big-chat.json!
    sess.history.append(ChatMessage(role="user", content="follow up", timestamp=2000.0))
    api._save_session(p, sess, "")
    assert json_reads == []

    # Simulate cold app restart (brand-new Api instance) — list_assistant_sessions loads .sessions_index.v1
    # and does NOT parse big-chat.json at all!
    cold_api = _MiniSessionsApi(sessions_dir)
    rows = cold_api.list_assistant_sessions()
    assert json_reads == []
    assert len(rows) == 1
    assert rows[0]["id"] == "big-chat"
    assert rows[0]["name"] == "大对话标题"
    assert rows[0]["note"] == "重要逆向备注"
    assert rows[0]["msg_count"] == 211
    assert ".sessions_index.v1" not in cold_api._collect_session_ids_on_disk()

    # External edit to big-chat.json changes (mtime_ns, size) -> transparently re-parsed once and re-indexed.
    stored = json.loads(orig_read_text(p, encoding="utf-8"))
    stored["name"] = "外部改名后"
    stored["note"] = "新备注"
    p.write_text(json.dumps(stored, ensure_ascii=False), encoding="utf-8")

    rows2 = cold_api.list_assistant_sessions()
    assert json_reads == ["big-chat.json"]
    assert rows2[0]["name"] == "外部改名后"
    assert rows2[0]["note"] == "新备注"

    # Deletion cleans up both storage and .sessions_index.v1 entry.
    del_res = cold_api.delete_assistant_session("big-chat")
    assert del_res["ok"] is True
    assert cold_api.list_assistant_sessions() == []

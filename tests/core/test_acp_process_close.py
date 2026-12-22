"""ACP process shutdown should not race the SDK message queue."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from argusai.core.agent_runtimes.acp_runtime import ACPAgentProcess
from argusai.core.agent_runtimes.models import AgentRuntimeConfig


def test_acp_process_close_stops_subprocess_before_connection() -> None:
    order: list[str] = []

    process = ACPAgentProcess(
        AgentRuntimeConfig(id="x", name="x", backend="acp", command="x"),
    )

    class FakeProc:
        returncode = None
        stdin = SimpleNamespace(close=lambda: order.append("stdin_close"))
        pid = 1

        async def wait(self):
            order.append("process_wait")
            self.returncode = 0

    connection = SimpleNamespace(close=AsyncMock(side_effect=lambda: order.append("connection_close")))
    process.process = FakeProc()
    process.connection = connection
    process._stderr_task = None

    asyncio.run(process.close())

    assert order.index("process_wait") < order.index("connection_close")
    assert process.process is None
    assert process.connection is None


def test_fetch_acp_config_options_closes_process_without_pool_error(monkeypatch) -> None:
    from argusai.core.agent_runtimes import acp_turn

    closed: list[bool] = []

    class FakeConnection:
        async def new_session(self, cwd: str, mcp_servers: list):
            return {
                "sessionId": "acp-sess-1",
                "configOptions": [
                    {
                        "id": "model",
                        "name": "Model",
                        "currentValue": "m1",
                        "options": [{"value": "m1", "name": "Model 1"}],
                    }
                ],
            }

        async def close_session(self, session_id: str):
            return None

    class FakeProcess:
        def __init__(self, runtime, *, cwd: str) -> None:
            self.connection = FakeConnection()

        async def initialize(self, *, timeout_seconds: float):
            return {"agentCapabilities": {}}

        async def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(acp_turn, "ACPAgentProcess", FakeProcess)
    result = asyncio.run(
        acp_turn.fetch_acp_config_options(
            AgentRuntimeConfig(id="x", name="x", backend="acp", command="x"),
            cwd="/tmp",
            timeout_seconds=5.0,
        )
    )
    assert result["ok"] is True
    assert result["acp_session_id"] == "acp-sess-1"
    assert result["config_options"][0]["id"] == "model"
    assert closed == [True]

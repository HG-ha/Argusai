"""One ACP assistant turn with normalized update callbacks."""

from __future__ import annotations

import asyncio
import base64
import binascii
import concurrent.futures
import hashlib
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import acp

from .acp_config import normalize_config_options
from .acp_pool import get_acp_runtime_pool, make_pool_key
from .acp_runtime import ACP_PERMISSION_HANDLER, ACPAgentProcess
from .models import AgentRuntimeConfig, SessionRuntimeBinding

ACP_UPDATE_CALLBACK = Callable[[dict[str, Any]], None]

# Some agents fabricate a placeholder assistant turn when the upstream model
# returns empty content, then forward it as a normal message chunk. Claude Code
# emits "No response requested." this way, often several times in a row.
SYNTHETIC_AGENT_TEXTS = (
    "No response requested.",
    "No response requested",
)


def strip_synthetic_agent_text(text: str) -> str:
    """Drop harness-fabricated placeholder text from a whole ACP agent message.

    Applied to the joined turn rather than to each chunk, so a sentinel split
    across two ``agent_message_chunk`` frames is still caught.
    """
    cleaned = text
    for sentinel in SYNTHETIC_AGENT_TEXTS:
        if sentinel in cleaned:
            cleaned = cleaned.replace(sentinel, "")
    return cleaned.strip() if cleaned != text else text


def is_synthetic_agent_chunk(text: str) -> bool:
    """True when a streamed chunk is nothing but a placeholder turn.

    Deliberately stricter than :func:`strip_synthetic_agent_text`: a chunk that
    merely mentions the phrase — a quoted transcript, say — is real content and
    must reach the user unedited.
    """
    clean = str(text or "").strip()
    if not clean:
        return False
    for sentinel in SYNTHETIC_AGENT_TEXTS:
        while clean.startswith(sentinel):
            clean = clean[len(sentinel):].strip()
    return not clean


@dataclass
class ACPTurnResult:
    ok: bool
    runtime_id: str
    acp_session_id: str = ""
    text: str = ""
    reasoning: str = ""
    stop_reason: str = ""
    updates: list[dict[str, Any]] = field(default_factory=list)
    agent_capabilities: dict[str, Any] = field(default_factory=dict)
    prompt_capabilities: dict[str, bool] = field(default_factory=dict)
    config_options: list[dict[str, Any]] = field(default_factory=list)
    session_restarted: bool = False
    host_context: dict[str, str] = field(default_factory=dict)
    usage: dict[str, int] = field(default_factory=dict)
    context_used: int = 0
    context_window: int = 0
    error_code: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "runtime_id": self.runtime_id,
            "acp_session_id": self.acp_session_id,
            "text": self.text,
            "reasoning": self.reasoning,
            "stop_reason": self.stop_reason,
            "updates": list(self.updates),
            "agent_capabilities": dict(self.agent_capabilities),
            "prompt_capabilities": dict(self.prompt_capabilities),
            "config_options": list(self.config_options),
            "session_restarted": self.session_restarted,
            "host_context": dict(self.host_context),
            "usage": dict(self.usage),
            "context_used": int(self.context_used or 0),
            "context_window": int(self.context_window or 0),
            "error_code": self.error_code,
            "error": self.error,
        }


def _normalize_acp_usage(raw: Any) -> dict[str, int]:
    """Convert ACP PromptResponse.usage into ArgusAI's canonical usage shape."""
    if not isinstance(raw, dict):
        return {}
    try:
        input_tokens = max(0, int(raw.get("inputTokens") or raw.get("input_tokens") or 0))
        output_tokens = max(0, int(raw.get("outputTokens") or raw.get("output_tokens") or 0))
        cache_hit = max(0, int(raw.get("cachedReadTokens") or raw.get("cached_read_tokens") or 0))
        cache_write = max(0, int(raw.get("cachedWriteTokens") or raw.get("cached_write_tokens") or 0))
        reasoning = max(0, int(raw.get("thoughtTokens") or raw.get("thought_tokens") or 0))
        total_tokens = max(0, int(raw.get("totalTokens") or raw.get("total_tokens") or 0))
    except (TypeError, ValueError):
        return {}
    if not any((input_tokens, output_tokens, cache_hit, cache_write, reasoning, total_tokens)):
        return {}
    if input_tokens == 0 and total_tokens > output_tokens:
        input_tokens = total_tokens - output_tokens
    cache_miss = max(0, input_tokens - cache_hit - cache_write)
    reply_tokens = max(0, output_tokens - reasoning)
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_hit_tokens": cache_hit,
        "cache_write_tokens": cache_write,
        "cache_miss_tokens": cache_miss,
        "reasoning_tokens": reasoning,
        "reply_tokens": reply_tokens,
    }


class ActiveACPTurn:
    """Thread-safe cancellation handle owned by the host runtime."""

    def __init__(self, loop: asyncio.AbstractEventLoop, process: ACPAgentProcess) -> None:
        self.loop = loop
        self.process = process
        self.session_id = ""
        self.cancel_requested = False

    def request_cancel(self) -> concurrent.futures.Future[Any] | None:
        self.cancel_requested = True
        if self.loop.is_closed():
            return None
        return asyncio.run_coroutine_threadsafe(self._cancel(), self.loop)

    async def _cancel(self) -> None:
        connection = self.process.connection
        if connection is not None and self.session_id:
            try:
                await connection.cancel(self.session_id)
            except Exception:
                pass
        await self.process.close()


def _model_dict(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", by_alias=True, exclude_none=True)
    return dict(value) if isinstance(value, dict) else {}


def _capability_enabled(value: Any) -> bool:
    # ACP v1 uses booleans; v2 uses an empty object to advertise support.
    return value is True or isinstance(value, dict)


def normalize_prompt_capabilities(agent_capabilities: dict[str, Any]) -> dict[str, bool]:
    """Normalize ACP v1/v2 prompt capability shapes to stable booleans."""
    raw = agent_capabilities.get("promptCapabilities")
    if not isinstance(raw, dict):
        session = agent_capabilities.get("session")
        session = session if isinstance(session, dict) else {}
        raw = session.get("prompt")
    raw = raw if isinstance(raw, dict) else {}
    return {
        "image": _capability_enabled(raw.get("image")),
        "audio": _capability_enabled(raw.get("audio")),
        "embedded_context": _capability_enabled(
            raw.get("embeddedContext", raw.get("embedded_context"))
        ),
        **({"system_prompt": True} if _supports_system_prompt(agent_capabilities) else {}),
        **({"system_prompt_override": True} if _supports_system_prompt_override(agent_capabilities) else {}),
    }


def _resource_uri(item: dict[str, Any]) -> str:
    from argusai.core.assistant.host_paths import attachment_host_path

    path = attachment_host_path(item) or str(item.get("sandbox_path") or "").strip()
    if not path:
        return ""
    try:
        return Path(path).expanduser().resolve().as_uri()
    except (OSError, ValueError):
        return ""


def _normalized_base64(value: Any) -> str:
    encoded = str(value or "")
    if encoded.startswith("data:"):
        marker = encoded.find(",")
        if marker < 0 or ";base64" not in encoded[:marker].lower():
            raise ValueError("invalid ACP attachment data URI")
        encoded = encoded[marker + 1:]
    encoded = "".join(encoded.split())
    if not encoded:
        raise ValueError("empty ACP attachment data")
    try:
        payload = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("invalid ACP attachment base64") from exc
    return base64.b64encode(payload).decode("ascii")


def _resource_prompt_block(
    item: dict[str, Any],
    raw: dict[str, Any],
    *,
    embedded_context: bool,
) -> Any | None:
    uri = _resource_uri(item)
    if not uri:
        return None
    mime = str(item.get("mime") or raw.get("mime") or "application/octet-stream")
    kind = str(raw.get("type") or item.get("type") or "").lower()
    text = raw.get("text")
    if (
        embedded_context
        and kind == "text"
        and isinstance(text, str)
        and len(text.encode("utf-8", errors="ignore")) <= 8 * 1024
    ):
        return acp.resource_block(acp.embedded_text_resource(uri, text, mime_type=mime))
    return acp.resource_link_block(
        str(item.get("name") or raw.get("name") or "attachment"),
        uri,
        mime_type=mime,
        size=int(item.get("size") or raw.get("size") or 0) or None,
        description="User-supplied file. Read it in place; write generated artifacts to the session sandbox.",
    )


def acp_host_instruction(*, greenlight_active: bool = False, allow_web_search: bool = False) -> str:
    """Use native workbench policy with external-runtime transport contracts."""
    from argusai.core.assistant.skills import _build_system_prompt

    return _build_system_prompt("", "", external_agent=True, greenlight_active=greenlight_active,
                                allow_web_search=allow_web_search)


def _supports_system_prompt(capabilities: dict[str, Any]) -> bool:
    session = capabilities.get("sessionCapabilities")
    return isinstance(session, dict) and isinstance(session.get("systemPrompt"), dict)


def _supports_system_prompt_override(capabilities: dict[str, Any]) -> bool:
    if not _supports_system_prompt(capabilities):
        return False
    prompt = capabilities["sessionCapabilities"]["systemPrompt"]
    modes = prompt.get("mode")
    return isinstance(modes, dict) and isinstance(modes.get("override"), dict)


def _system_prompt_payload(instruction: str, user_habits: str, *, mode: str = "append") -> dict[str, Any] | None:
    content = []
    if mode == "override":
        instruction = instruction.replace(
            "This appended guidance does not replace your runtime's own policies.",
            "These client instructions replace the runtime's default role and workflow guidance. "
            "Continue to follow workspace instructions and runtime permissions; this mode grants no additional access.",
        )
    if instruction.strip():
        content.append({"type": "text", "text": instruction})
    if user_habits.strip():
        content.append({"type": "text", "text": "[ArgusAI user preferences]\n" + user_habits})
    return {"mode": mode, "content": content} if content else None


def _host_context_stamp(
    session_id: str, instruction: str, user_habits: str, *, delivery: str,
) -> dict[str, str]:
    return {
        "session_id": session_id,
        "instruction_hash": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
        "profile_hash": hashlib.sha256(user_habits.encode("utf-8")).hexdigest(),
        "delivery": delivery,
    }


def _host_prompt_blocks(
    binding: SessionRuntimeBinding,
    session_id: str,
    instruction: str,
    user_habits: str,
    *,
    new_session: bool = False,
) -> tuple[list[Any], dict[str, str]]:
    if not instruction:
        return [], {}
    stamp = _host_context_stamp(session_id, instruction, user_habits, delivery="prompt")
    previous = binding.acp_host_context
    same_session = (
        not new_session
        and previous.get("session_id") == session_id
        and previous.get("delivery", "prompt") == "prompt"
    )
    blocks = []
    if not same_session or previous.get("instruction_hash") != stamp["instruction_hash"]:
        blocks.append(acp.text_block(instruction))
    if (same_session and previous.get("profile_hash") != stamp["profile_hash"]) or (not same_session and user_habits):
        profile = user_habits or "The saved user preferences have been cleared; use the current user's instructions."
        blocks.append(acp.text_block("[ArgusAI user preferences update]\n" + profile))
    return blocks, stamp


def acp_workspace_instruction(cwd: str, *, project: bool) -> str:
    """Tell a local Agent it already lives in the chosen project directory."""
    path = str(cwd or "").strip()
    if not project or not path:
        return ""
    return (
        "[ArgusAI workspace] Your working directory is already "
        f"`{path}`. Use your own filesystem and shell tools there. "
        "ArgusAI `sandbox_*` / `run_shell_snippet` write to a separate "
        "session scratch folder, not this project.\n\n"
    )


def build_acp_prompt_blocks(
    message: str,
    attachments: list[dict[str, Any]],
    attachment_resources: list[dict[str, Any]],
    prompt_capabilities: dict[str, bool],
) -> list[Any]:
    """Build one capability-safe ACP prompt without guessing model support."""
    blocks: list[Any] = []
    if message:
        blocks.append(acp.text_block(message))
    embedded_context = bool(prompt_capabilities.get("embedded_context"))
    for index, raw in enumerate(attachments):
        if not isinstance(raw, dict):
            continue
        item = (
            attachment_resources[index]
            if index < len(attachment_resources)
            and isinstance(attachment_resources[index], dict)
            else raw
        )
        kind = str(raw.get("type") or "").lower()
        data = raw.get("data_base64") or raw.get("data") or ""
        mime = str(raw.get("mime") or "application/octet-stream")
        if kind == "image" and prompt_capabilities.get("image") and data:
            blocks.append(acp.image_block(
                _normalized_base64(data),
                mime,
                uri=_resource_uri(item) or None,
            ))
            continue
        if kind == "audio" and prompt_capabilities.get("audio") and data:
            blocks.append(acp.audio_block(_normalized_base64(data), mime))
            continue
        resource = _resource_prompt_block(
            item,
            raw,
            embedded_context=embedded_context,
        )
        if resource is not None:
            blocks.append(resource)
    return blocks


async def _apply_preferred_config(
    connection: Any,
    session_id: str,
    preferred: dict[str, str | bool],
    *,
    known_options: list[dict[str, Any]],
    deadline: float | None = None,
) -> list[dict[str, Any]]:
    """Apply persisted configId→value preferences; return latest options."""
    options = list(known_options)
    if not preferred:
        return options
    known_ids = {str(item.get("id") or "") for item in options}
    for config_id, value in preferred.items():
        if deadline is not None and time.monotonic() >= deadline:
            break
        key = str(config_id or "").strip()
        if not key:
            continue
        # Skip unknown ids when we already have a snapshot — avoids noisy errors
        # on agents that never advertised this option.
        if known_ids and key not in known_ids:
            continue
        try:
            coro = connection.set_config_option(key, session_id, value)
            if deadline is not None:
                response = await asyncio.wait_for(
                    coro,
                    timeout=max(0.001, deadline - time.monotonic()),
                )
            else:
                response = await coro
        except asyncio.TimeoutError:
            if deadline is not None and time.monotonic() >= deadline:
                break
            continue
        except Exception:
            continue
        refreshed = normalize_config_options(
            _model_dict(response).get("configOptions")
        )
        if refreshed:
            options = refreshed
            known_ids = {str(item.get("id") or "") for item in options}
    return options


async def fetch_acp_config_options(
    runtime: AgentRuntimeConfig,
    *,
    cwd: str,
    preferred: dict[str, str | bool] | None = None,
    timeout_seconds: float = 45.0,
) -> dict[str, Any]:
    """Open a short ACP session solely to read (and optionally apply) configOptions."""
    total_timeout = max(1.0, float(timeout_seconds))
    deadline = time.monotonic() + total_timeout
    raw_cwd = str(cwd or "").strip()
    if raw_cwd:
        try:
            resolved_cwd = str(Path(raw_cwd).expanduser().resolve())
        except (OSError, ValueError):
            resolved_cwd = str(Path(raw_cwd).expanduser())
    else:
        resolved_cwd = ""
    process = ACPAgentProcess(runtime, cwd=resolved_cwd)
    try:
        initialized = await process.initialize(
            timeout_seconds=min(30.0, max(1.0, deadline - time.monotonic()))
        )
        initialized_payload = _model_dict(initialized)
        capabilities = dict(initialized_payload.get("agentCapabilities") or {})
        connection = process.connection
        if connection is None:
            raise RuntimeError("ACP connection is unavailable after initialize")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise asyncio.TimeoutError("ACP config probe deadline expired before session/new")
        created = await asyncio.wait_for(
            connection.new_session(resolved_cwd, mcp_servers=[]),
            timeout=remaining,
        )
        payload = _model_dict(created)
        session_id = str(payload.get("sessionId") or "")
        options = normalize_config_options(payload.get("configOptions"))
        if session_id and preferred:
            options = await _apply_preferred_config(
                connection,
                session_id,
                preferred,
                known_options=options,
                deadline=deadline,
            )
        if session_id and hasattr(connection, "close_session"):
            close_timeout = min(3.0, max(0.05, deadline - time.monotonic()))
            try:
                await asyncio.wait_for(connection.close_session(session_id), timeout=close_timeout)
            except Exception:
                pass
        return {
            "ok": True,
            "acp_session_id": session_id,
            "config_options": options,
            "agent_capabilities": capabilities,
            "prompt_capabilities": normalize_prompt_capabilities(capabilities),
        }
    except Exception as exc:
        return {
            "ok": False,
            "error_code": "acp_config_probe_failed",
            "error": f"{type(exc).__name__}: {exc}",
            "config_options": [],
        }
    finally:
        await process.close()


async def run_acp_turn(
    runtime: AgentRuntimeConfig,
    binding: SessionRuntimeBinding,
    *,
    message: str,
    cwd: str,
    attachments: list[dict[str, Any]] | None = None,
    attachment_resources: list[dict[str, Any]] | None = None,
    on_update: ACP_UPDATE_CALLBACK | None = None,
    on_active: Callable[[ActiveACPTurn], None] | None = None,
    on_permission: ACP_PERMISSION_HANDLER | None = None,
    mcp_servers: list[Any] | None = None,
    stateless_message: str = "",
    host_instruction: str = "",
    user_habits: str = "",
    timeout_seconds: float = 604800,
    continuation_session: Any = None,
    greenlight_active: bool = False,
    pool_key: str = "",
    keep_alive: bool = False,
) -> ACPTurnResult:
    """Run initialize → session/new|load → optional set_config_option → prompt."""
    updates: list[dict[str, Any]] = []
    text_parts: list[str] = []
    thought_parts: list[str] = []
    config_options: list[dict[str, Any]] = list(binding.acp_config_options)
    capabilities: dict[str, Any] = {}
    prompt_capabilities: dict[str, bool] = dict(binding.acp_prompt_capabilities)
    turn_usage: dict[str, int] = {}
    context_usage: dict[str, int] = {"used": 0, "size": 0}
    replaying = False
    system_prompt_method = ""

    def _event_sink(envelope: dict[str, Any]) -> None:
        update = envelope.get("update")
        if not isinstance(update, dict):
            return
        if replaying:
            # `session/load` re-emits the whole transcript as session/update
            # notifications before it answers. That history is already on
            # screen, and counting it here would repeat the previous answer
            # above the new one and prepend it to this turn's text.
            return
        kind = str(update.get("sessionUpdate") or "")
        if kind == "usage_update":
            try:
                used = max(0, int(update.get("used") or 0))
                size = max(0, int(update.get("size") or 0))
                if used:
                    context_usage["used"] = used
                if size:
                    context_usage["size"] = size
            except (TypeError, ValueError):
                pass
        elif kind == "config_option_update":
            refreshed = normalize_config_options(
                update.get("configOptions") or update.get("config_options")
            )
            if refreshed:
                config_options[:] = refreshed
        content = update.get("content")
        if (
            kind in {"agent_message_chunk", "agent_thought_chunk"}
            and isinstance(content, dict)
            and content.get("type") == "text"
        ):
            raw_text = str(content.get("text") or "")
            if is_synthetic_agent_chunk(raw_text):
                return
            if kind == "agent_message_chunk":
                text_parts.append(raw_text)
            else:
                thought_parts.append(raw_text)
        updates.append(update)
        if on_update is not None:
            on_update(update)

    owner_key = str(pool_key or "").strip()
    use_pool = bool(keep_alive and owner_key)
    pool = get_acp_runtime_pool() if use_pool else None
    entry_key = make_pool_key(runtime.id, cwd, owner_key) if use_pool else ("", "", "")
    reused = False
    if pool is not None:
        process, reused = await pool.acquire(
            runtime,
            owner_key=owner_key,
            cwd=cwd,
            loop=asyncio.get_running_loop(),
            factory=lambda: ACPAgentProcess(
                runtime,
                event_sink=_event_sink,
                permission_handler=on_permission,
                cwd=cwd,
            ),
        )
        if reused:
            callbacks = getattr(process, "callbacks", None)
            if callbacks is not None:
                callbacks._event_sink = _event_sink
                callbacks._permission_handler = on_permission
    else:
        process = ACPAgentProcess(
            runtime,
            event_sink=_event_sink,
            permission_handler=on_permission,
            cwd=cwd,
        )
    active = ActiveACPTurn(asyncio.get_running_loop(), process)
    release_healthy = False
    final_session_id = ""
    if continuation_session is not None:
        continuation_session._cancel_requested = False
        continuation_session._pause_after_current_response = False
        continuation_session._user_decision_requested = False
        continuation_session._acp_terminal_reply = False
        continuation_session._todos_touched_this_turn = False
        continuation_session._auto_continue_progress_sig = None
        continuation_session._auto_continue_stalled = False
        continuation_session._arm_turn_deadline()
    if on_active is not None:
        on_active(active)

    def _cancelled_result() -> ACPTurnResult:
        return ACPTurnResult(
            ok=False,
            runtime_id=runtime.id,
            acp_session_id=active.session_id or binding.acp_session_id,
            text=strip_synthetic_agent_text("".join(text_parts)),
            reasoning=strip_synthetic_agent_text("".join(thought_parts)),
            updates=updates,
            agent_capabilities=capabilities,
            prompt_capabilities=prompt_capabilities,
            config_options=config_options,
            usage=turn_usage,
            context_used=context_usage["used"],
            context_window=context_usage["size"],
            error_code="acp_turn_cancelled",
            error="ACP turn cancelled",
        )

    deadline = time.monotonic() + max(1.0, float(timeout_seconds))
    setup_deadline = min(deadline, time.monotonic() + 60.0)
    try:
        if active.cancel_requested:
            return _cancelled_result()
        cached_init = getattr(process, "_cached_initialize_payload", None)
        if not isinstance(cached_init, dict):
            raw_init = getattr(process, "_initialize_payload", None)
            if isinstance(raw_init, dict):
                cached_init = raw_init
        if reused and process.connection is not None and isinstance(cached_init, dict):
            initialize_payload = dict(cached_init)
        else:
            if callable(getattr(process, "start", None)):
                await process.start()
                if active.cancel_requested:
                    return _cancelled_result()
            initialize = await process.initialize(
                timeout_seconds=min(30.0, max(1.0, deadline - time.monotonic()))
            )
            if active.cancel_requested:
                return _cancelled_result()
            initialize_payload = _model_dict(initialize)
            try:
                process._cached_initialize_payload = dict(initialize_payload)
            except Exception:
                pass
        capabilities = dict(initialize_payload.get("agentCapabilities") or {})
        prompt_capabilities = normalize_prompt_capabilities(capabilities)
        if binding.acp_system_prompt_mode == "override" and not _supports_system_prompt_override(capabilities):
            release_healthy = True
            return ACPTurnResult(
                ok=False, runtime_id=runtime.id, agent_capabilities=capabilities,
                prompt_capabilities=prompt_capabilities,
                error_code="acp_system_prompt_override_unsupported",
                error="当前本地 Agent 未声明 systemPrompt.override 能力，无法替换默认系统指令；请新建追加模式对话或使用支持此能力的 Agent。",
            )
        if binding.acp_system_prompt_mode == "override" and not host_instruction.strip():
            raise ValueError("systemPrompt.override requires complete ArgusAI host instructions")
        if greenlight_active and not _supports_system_prompt(capabilities):
            release_healthy = True
            return ACPTurnResult(
                ok=False, runtime_id=runtime.id, agent_capabilities=capabilities,
                prompt_capabilities=prompt_capabilities,
                error_code="acp_system_prompt_required",
                error="当前本地 Agent 未声明 systemPrompt 能力，无法应用授权模式；请关闭授权模式或使用支持的 Agent。",
            )
        system_prompt = (
            _system_prompt_payload(host_instruction, user_habits, mode=binding.acp_system_prompt_mode)
            if _supports_system_prompt(capabilities) else None
        )
        connection = process.connection
        if connection is None:
            raise RuntimeError("ACP connection is unavailable after initialize")
        if active.cancel_requested:
            return _cancelled_result()
        session_restarted = False
        session_created = False
        prompt_message = message
        if binding.acp_session_id and capabilities.get("loadSession"):
            replaying = True
            try:
                load_timeout = max(0.001, setup_deadline - time.monotonic())
                if time.monotonic() >= setup_deadline:
                    raise asyncio.TimeoutError("ACP session/load deadline expired")
                if system_prompt is not None:
                    system_prompt_method = "session/load"
                    loaded = await asyncio.wait_for(
                        process.load_session(
                            cwd, binding.acp_session_id, mcp_servers=list(mcp_servers or []),
                            system_prompt=system_prompt,
                        ),
                        timeout=load_timeout,
                    )
                    system_prompt_method = ""
                else:
                    loaded = await asyncio.wait_for(
                        connection.load_session(
                            cwd, binding.acp_session_id, mcp_servers=list(mcp_servers or []),
                        ),
                        timeout=load_timeout,
                    )
                # Notifications are dispatched on their own tasks, so the tail
                # of the replay can still arrive after the response does.
                await asyncio.sleep(0.05)
            finally:
                replaying = False
            loaded_payload = _model_dict(loaded) if loaded is not None else {}
            refreshed = normalize_config_options(loaded_payload.get("configOptions"))
            if refreshed:
                config_options = refreshed
            session_id = binding.acp_session_id
        else:
            session_created = True
            session_restarted = bool(binding.acp_session_id)
            create_timeout = max(0.001, setup_deadline - time.monotonic())
            if time.monotonic() >= setup_deadline:
                raise asyncio.TimeoutError("ACP session/new deadline expired")
            if system_prompt is not None:
                system_prompt_method = "session/new"
                created = await asyncio.wait_for(
                    process.new_session(
                        cwd, mcp_servers=list(mcp_servers or []), system_prompt=system_prompt,
                    ),
                    timeout=create_timeout,
                )
                system_prompt_method = ""
            else:
                created = await asyncio.wait_for(
                    connection.new_session(cwd, mcp_servers=list(mcp_servers or [])),
                    timeout=create_timeout,
                )
            created_payload = _model_dict(created)
            session_id = str(created_payload.get("sessionId") or "")
            if not session_id:
                raise RuntimeError("ACP agent returned an empty session id")
            refreshed = normalize_config_options(created_payload.get("configOptions"))
            if refreshed:
                config_options = refreshed
            if session_restarted and stateless_message:
                prompt_message = stateless_message
        active.session_id = session_id
        if active.cancel_requested:
            return _cancelled_result()
        config_options = await _apply_preferred_config(
            connection,
            session_id,
            dict(binding.acp_config or {}),
            known_options=config_options,
            deadline=setup_deadline,
        )
        prompt_attachments = [
            dict(item) for item in list(attachments or []) if isinstance(item, dict)
        ]
        if (
            any(str(item.get("type") or "").lower() == "image" for item in prompt_attachments)
            and not prompt_capabilities.get("image")
        ):
            release_healthy = True
            final_session_id = session_id
            return ACPTurnResult(
                ok=False,
                runtime_id=runtime.id,
                acp_session_id=session_id,
                updates=updates,
                agent_capabilities=capabilities,
                prompt_capabilities=prompt_capabilities,
                config_options=config_options,
                session_restarted=session_restarted,
                error_code="acp_image_unsupported",
                error="This local Agent does not advertise ACP image prompt support.",
            )
        prompt_blocks = build_acp_prompt_blocks(
            prompt_message,
            prompt_attachments,
            [
                dict(item)
                for item in list(attachment_resources or [])
                if isinstance(item, dict)
            ],
            prompt_capabilities,
        )
        if not prompt_blocks:
            release_healthy = True
            final_session_id = session_id
            return ACPTurnResult(
                ok=False,
                runtime_id=runtime.id,
                acp_session_id=session_id,
                updates=updates,
                agent_capabilities=capabilities,
                prompt_capabilities=prompt_capabilities,
                config_options=config_options,
                session_restarted=session_restarted,
                error_code="acp_prompt_empty",
                error="No ACP-compatible prompt content remained after validation.",
            )
        if system_prompt is not None:
            host_blocks = []
            host_context = _host_context_stamp(
                session_id, host_instruction, user_habits, delivery="system_prompt",
            )
        else:
            host_blocks, host_context = _host_prompt_blocks(
                binding, session_id, host_instruction, user_habits, new_session=session_created,
            )
        prompt_blocks = [*host_blocks, *prompt_blocks]
        while True:
            if active.cancel_requested:
                return _cancelled_result()
            offset = len(text_parts)
            response = await asyncio.wait_for(
                connection.prompt(session_id, prompt_blocks),
                timeout=max(0.001, deadline - time.monotonic()),
            )
            await asyncio.sleep(0.05)
            step_payload = _model_dict(response)
            step_usage = _normalize_acp_usage(step_payload.get("usage"))
            if step_usage:
                for key, val in step_usage.items():
                    turn_usage[key] = turn_usage.get(key, 0) + val
            if active.cancel_requested or time.monotonic() >= deadline:
                break
            if str(step_payload.get("stopReason") or "") != "end_turn":
                break
            followup = acp_native_continuation(continuation_session, "".join(text_parts[offset:]))
            if not followup:
                break
            prompt_blocks = [acp.text_block(followup)]
        # ACP notifications and the prompt response share one byte stream, but
        # the SDK dispatches them on separate tasks. Yield briefly so updates
        # that preceded the response are committed before we snapshot/close.
        await asyncio.sleep(0.05)
        response_payload = _model_dict(response)
        stalled = bool(getattr(continuation_session, "_auto_continue_stalled", False))
        release_healthy = not stalled
        final_session_id = session_id
        return ACPTurnResult(
            ok=not stalled,
            runtime_id=runtime.id,
            acp_session_id=session_id,
            text=strip_synthetic_agent_text("".join(text_parts)),
            reasoning=strip_synthetic_agent_text("".join(thought_parts)),
            stop_reason=str(response_payload.get("stopReason") or ""),
            updates=updates,
            agent_capabilities=capabilities,
            prompt_capabilities=prompt_capabilities,
            config_options=config_options,
            session_restarted=session_restarted,
            host_context=host_context,
            usage=turn_usage,
            context_used=context_usage["used"],
            context_window=context_usage["size"],
            error_code="acp_progress_stalled" if stalled else "",
            error="ACP 任务仍有未完成 Todo，但没有新的进展；已停止自动续跑，请检查任务状态。" if stalled else "",
        )
    except asyncio.TimeoutError:
        return ACPTurnResult(
            ok=False,
            runtime_id=runtime.id,
            acp_session_id=active.session_id or binding.acp_session_id,
            text=strip_synthetic_agent_text("".join(text_parts)),
            reasoning=strip_synthetic_agent_text("".join(thought_parts)),
            updates=updates,
            agent_capabilities=capabilities,
            prompt_capabilities=prompt_capabilities,
            config_options=config_options,
            usage=turn_usage,
            context_used=context_usage["used"],
            context_window=context_usage["size"],
            error_code="acp_turn_timeout",
            error=(f"ACP {system_prompt_method} with systemPrompt.{binding.acp_system_prompt_mode} timed out"
                   if system_prompt_method else f"ACP turn timed out after {timeout_seconds:g} seconds"),
        )
    except Exception as exc:
        cancelled = active.cancel_requested
        return ACPTurnResult(
            ok=False,
            runtime_id=runtime.id,
            acp_session_id=active.session_id or binding.acp_session_id,
            text=strip_synthetic_agent_text("".join(text_parts)),
            reasoning=strip_synthetic_agent_text("".join(thought_parts)),
            updates=updates,
            agent_capabilities=capabilities,
            prompt_capabilities=prompt_capabilities,
            config_options=config_options,
            usage=turn_usage,
            context_used=context_usage["used"],
            context_window=context_usage["size"],
            error_code="acp_turn_cancelled" if cancelled else "acp_turn_failed",
            error=("ACP turn cancelled" if cancelled else (
                f"ACP {system_prompt_method} with systemPrompt.{binding.acp_system_prompt_mode} failed: {type(exc).__name__}: {exc}"
                if system_prompt_method else f"{type(exc).__name__}: {exc}"
            )),
        )
    finally:
        if pool is not None:
            await pool.release(
                entry_key,
                healthy=bool(release_healthy and not active.cancel_requested),
                acp_session_id=final_session_id or active.session_id,
                process=process,
            )
        else:
            await process.close()


def acp_native_continuation(session: Any, reply: str) -> str:
    """Use the native Todo/progress guard, never a model-answer retry loop."""
    if session is None:
        return ""
    if (getattr(session, "_cancel_requested", False)
            or getattr(session, "_acp_terminal_reply", False)
            or getattr(session, "_pause_after_current_response", False)
            or getattr(session, "_pending", None)):
        return ""
    if not session._should_auto_continue(reply) or not session._auto_continue_allowed(0):
        return ""
    return session._build_auto_continue_prompt().replace("invoke_catalogue_tool", "argusai_invoke_tool")

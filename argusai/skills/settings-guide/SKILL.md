---
name: settings-guide
description: Help users configure AI endpoints, outbound/system proxies, local ACP Agents, macOS permissions, browser attach, reverse toolchains, user habits, and application settings. Use when the user asks about setting up AI, adding endpoints, configuring models, API keys, proxies, local coding Agents, permissions, or troubleshooting connection issues.
trigger-keywords:
  - "\\b(settings|endpoint|api key|model config|ai connection|outbound proxy|system proxy|acp|local agent|macos permission)\\b"
  - "端点|模型配置|API.?密钥|连接测试|设置页|出站代理|系统代理|本地.?Agent|权限"
---

## Settings Guide

### AI Endpoints
Add endpoints in Settings — two types available:
- **OpenAI Compatible**: works with OpenAI, DeepSeek, Ollama, vLLM, Qwen, and any `/v1/chat/completions` endpoint.
- **Anthropic**: for Anthropic-compatible endpoints.

User fills: base URL, API key, model name. Each endpoint has a priority — higher tried first.

### Connection Issues
- Check base URL reachable, API key valid, model name exists, no firewall/proxy block.

### Proxy Config (Two Distinct Planes)
- **Outbound Proxy (Settings → Network / Proxy)**: upstream proxy for target HTTP checks and shell tool execution (transparently injected via proxy env vars). Keep a **System Proxy** option separately when the user's AI API endpoints themselves need to traverse a proxy.
- **Passive MITM Proxy (`#/proxy`, default `127.0.0.1:8866`)**: captures/inspects target traffic locally. Change port if in use, or host to `0.0.0.0` only behind a trusted boundary. See `proxy-guide`.

### Local Agents (ACP Runtimes)
- Manage built-in (`native`) and external ACP coding Agents (Codex, Claude Code, Cursor, Antigravity, etc.) under **Local Agents** (`#/local-agents`).
- In Agent chat, call `list_agent_runtimes()` to inspect enabled/available ACP `runtime_id`s before delegating via `spawn_external_agent` or `team_add_member(backend="acp", runtime_id=...)`. See `multi-agent-orchestration`.

### Browser
- Settings → **Browser** is split into two tabs:
  - **Headless browser**: pick which Chromium-family browser the managed headless instance should use. Empty channel + empty executable_path = auto-detect (system Chrome / Edge / Brave first, Playwright bundle as fallback). Use **Rescan** or **Download Playwright Chromium**.
  - **Reuse my running browser (CDP attach)**: connect the assistant to the user's real running browser so it can see open tabs and reuse the logged-in session ("Relaunch & attach", "Connect to endpoint", "Detach").
- For the full workflow, decision rules, and safety guardrails see `browser-attach-workflow`.

### AI Assistant Tools & Safety
- Organized into three flat tabs: **Execution & Compaction**, **Default Allowed for New Sessions**, and **Auto-Archive Tools**.

### macOS Permissions
- On macOS, **Settings → macOS Permissions** (`#/settings/macos_permissions`) and the Agent chat header permission popover check Accessibility, Screen Recording, and Input Monitoring for the currently running `.app` path/bundle, with Copy Path, Drag-to-Add guidance, Refresh, and System Settings deep-links. Non-macOS platforms fall back away from that section automatically.

### Agent Skills
- Built-in skills live in the package (read-only); user-created and overridden skills live under `<data_root>/skills/` and are managed from the **Skills** sidebar page (`#/skills`) or `argusai skills` CLI with live hot reload and `scripts/` / `references/` / `assets/` support.
- The main Agent can also create, edit, toggle, add resource/script files to, and delete/revert skills via `skill_save`, `skill_save_file`, `skill_set_enabled`, and `skill_delete` (all confirmation-gated, following the session's auto-approve settings). Keep `SKILL.md` under 300 lines and place large guides in `references/`.
- To browse and import community skills from the **Skill Marketplace** (`skills.sh` or GitHub `owner/repo`), use `skill_marketplace_search` (read-only), `skill_marketplace_preview` (read-only; inspect content and any `scripts/` first), and `skill_marketplace_install` (confirmation-gated; never auto-executes scripts).

### Reverse toolchain (JADX / Frida / APKTool / capa / …)
- **Settings → Reverse toolchain paths**: optional absolute paths when tools are not on PATH. **Scan PATH** detects installed binaries; **Install** downloads supported tools into `data_root/tools/reverse/` and saves paths (needs network + user click).
- With user confirmation, the Agent may call **`reverse_toolchain_install(tool=…)`** for the same managed installs (frida, jadx, apktool, adb, capa, yara, ghidra, innoextract, zipalign, apksigner, objection). **class-dump / jarsigner** remain manual-only — point to docs.
- When a reverse tool returns `blocked: true` / `toolchain_required` and `can_install: true`, prefer managed install over ad-hoc shell/pip. **Do not** `run_shell_snippet` or `sandbox_pip_install` for reverse CLIs.
- Runtime exceptions are different: **managed Python/Node/webcrack/WABT** install from Settings → Sandbox runtimes (or `runtime_install`) and follow `session-sandbox-workflow` / the WASM workflow; bundled **sqlmap** follows the SQLi workflow — none of them belong to the reverse toolchain list above.

### User Habits Profile
- The user habits profile lives in `settings.json` under `user_habits`; it is separate from the knowledge base and from session todos.
- Non-empty profile fields are injected into the assistant system prompt each turn through `profile_prompt_summary`, so the AI should follow them without calling a read tool first.
- The AI should automatically summarize durable user preferences into update suggestions. Examples: preferred response language/style, desired report format, risk tolerance, audit focus, workflows to avoid, or repeated corrections such as "do not do X".
- Do not store one-off task facts, credentials, secrets, target-specific vulnerability details, or temporary instructions in the profile.
- The Settings page section is collapsed by default. Users can edit it manually there.
- Tool governance:
  - `user_profile_read` is read-only.
  - `user_profile_suggest_update` proposes a patch and goes through a confirmation card; use it proactively when a durable preference is observed.
  - `user_profile_apply_update` writes settings and must go through the confirmation framework; the runtime injects `confirm_label=APPLY_USER_PROFILE` only after approval.
  - Do not ask the model to provide `confirm_label` manually. Do not treat global auto-allow as permission to bypass profile-write confirmation.

### Persistence
Settings live in the user-level `settings.json` managed by `PathManager`; they survive restarts. Call `get_settings` before changing.

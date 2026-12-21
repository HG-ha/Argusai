---
name: js-reverse
description: Use for any JavaScript reverse-engineering task — deobfuscation, source map recovery, webpack/Vite/Rollup unpacking, dynamic browser hooks, custom sign/encrypt scheme recovery, WASM disassembly, Python-only PoC generation. Use when the user asks "how does this site sign requests", "deobfuscate this bundle", "what algorithm is in this JS", "reproduce this token in Python", or anything similar.
trigger-keywords:
  - "\\b(deobfuscat|sourcemap|source map|webpack|js[- ]?reverse|webcrack)\\b"
  - "\\b(sign requests?|encrypt|token|wasm|bundle)\\b.*\\b(js|javascript|python poc)\\b"
  - "反混淆|签名.*(算法|参数)|逆向.*js|webpack.*打包"
---

## JS Reverse Workflow

This skill orchestrates ArgusAI's full reverse-engineering toolchain. Every serious task creates a **Case** for cross-domain evidence (`target_map_upsert` for live asset/relation tracking) and a **ReverseJob** for JS/WASM-specific artifacts, hooks, findings, and reproducers.

The hard rule: **bytes go to disk, not into chat**. Raw bundles, WAT dumps, base64 WASM, and multi-MB JSON traces live as artifacts on disk; reference them by path or `job_id`.

> Detailed reference for built-in hook recipes, signed request replay, crypto reproduction, hosted Node/JSVMP runtime, WebSocket/SSE/gRPC-Web interception, WASM disassembly, and standalone Python PoC delivery lives in `references/recipes-and-hooks.md`. Read it on demand with:
> `skill_read_resource(name="js-reverse", path="references/recipes-and-hooks.md")`

### Always start here

1. **Open or create the Case.** Use `case_create(target_type='url', domain='web')` and check `target_map_get` if resuming.
2. **Open or create the ReverseJob.** Call `reverse_job_list` first; otherwise `reverse_job_create({target, scope, intent})`.
3. **Prefer source when available.** If a matching local source root is provided, call `codebase_scope_set`, inspect `codebase_tree` / `codebase_entrypoints`, and read via `codebase_search` / `codebase_read`. Keep ReverseJob for deployed bundles, missing maps, obfuscation, or build mismatches.
4. **Snapshot the page.** Call `browser_probe(url=...)` (or `browser_use_tab` in attach mode when already logged in). Save rendered HTML, inline `<script>` bodies, links, and forms via `reverse_artifact_add(job_id, content=..., kind='entry')`.
5. **Inventory the JS surface.** Use `js_asset_inventory(html=..., source_url=...)`. Fetch interesting assets with `js_fetch_asset(url=..., meta_only=true)` first to learn size before paging or pulling.
6. **Bootstrap the business surface.** Run `js_api_extract`, `api_inventory_build`, and `business_surface_extract`. Prioritize signing/auth/payment/tenant/admin flows over isolated utility hashes, and re-run after dynamic captures, login, or role changes.

### Decision tree (stop at first match)

#### Q1 — Source map available?
1. `source_map_discover(source_url=..., code=...)` → fetch → `source_map_recover(map_text=..., source_url=...)`.
2. Indexed/sectioned maps → `source_map_recover_indexed`; `data:` URIs → `source_map_decode_data_uri`; auth-protected maps → attach mode + `browser_evaluate`.
3. Save recovered originals as artifacts and jump to Q6.

#### Q2 — Packed / trivially encoded?
- `js_decode_literal(text=...)` for `\x` / `\u` / hex / base64 literals.
- `js_deobfuscate(code=...)` or `js_beautify(code=...)` for safe static cleanup.
- `p.a.c.k.e.r.` wrappers → `js_eval_unpack(code=...)`.
- Heavy obfuscation (`obfuscator.io`, flattening, rotated arrays) → `js_deobfuscate_heavy(code=..., job_id=...)` (webcrack-backed).

#### Q3 — Bundler (`webpack` / `vite` / `rollup` / `parcel` / `systemjs` / `browserify`)?
- Classify first with `js_detect_bundler(code=..., source_url=...)` / `js_bundle_analyze(code=...)`.
- Webpack → `webpack_modules_extract` + `webpack_module_read`.
- Other bundlers → `js_unpack_bundle(code=..., job_id=...)` (auto-adds `kind='chunk'` artifacts).

#### Q4 — Obfuscated (`obfuscator.io`, control-flow flattening)?
- `js_string_array_map`, `js_constant_fold_preview`, `js_control_flow_hints`, and `js_deobfuscate_heavy`.
- AST helpers: `js_ast_inventory`, `js_ast_string_array_decode`, `js_function_dependency_graph`.

#### Q5 — JSVMP (`while (true) switch (op)` bytecode dispatcher)?
Do not jump straight to browser replay. Confirm dispatcher shape with `js_control_flow_hints`, load the artifact into the hosted Node runtime (`js_runtime_create` → `js_runtime_load` → `js_runtime_patch` → `js_runtime_instrument`/`js_runtime_hook` → `js_runtime_call` → `js_runtime_drain`), persist samples via `reverse_oracle_add`, and verify layer by layer with `python_reproducer_verify`. Pull `references/recipes-and-hooks.md` for full parameters.

#### Q6 — Readable source triage (grep first, never dump whole files)
- `js_crypto_detect` / `js_search(pattern='CryptoJS.|crypto.subtle.|KJUR.|JSEncrypt')` for crypto entry points.
- `js_api_extract` + `api_inventory_build` / `api_spec_import` + `business_surface_extract` for endpoints and business meaning.
- `js_signature_candidates` + `js_dependency_trace` + `js_slice_context` for surgical slicing.
- `js_request_rebuild_hint` when mapping discovered signing logic back into replayable HTTP requests.

### File I/O — grep first, read second

1. `stat_text_file(path=...)` (`line_count == 1` means minified → switch to `grep_text(mode='context')` + `read_text_slice`).
2. `extract_strings(path=..., kind='url'|'base64'|'jwt'|'data_uri'|'hex'|'high_entropy')` for minified bundles.
3. For ReverseJob artifacts, page via `reverse_artifact_read(job_id, artifact_id, offset_bytes=..., max_bytes=...)`.

### Anti-bot, fingerprinting, captchas

- TLS / HTTP2 fingerprint (JA3, Akamai BMP): use `http_curl` / `http_request_impersonate`.
- Canvas / WebGL / audio / mouse / `navigator.webdriver`: see `references/recipes-and-hooks.md` recipes.
- Commercial CAPTCHAs (Turnstile, hCaptcha, GeeTest, Tencent, FunCaptcha): detect with `captcha_detect` and stop — ask the user for a token or reuse their solved attached session.

### Saving conclusions & PoC delivery

- Persist findings with `reverse_finding_add(job_id, title=..., body=..., kind=..., confidence=...)` and update `target_map_upsert`.
- Persist verified scripts with `reverse_reproduce_add(job_id, name=..., content=..., lang='python', from_finding=..., verified=true)` and/or export a standalone bundle via `create_python_poc(...)`.

### Out of scope

- Solving commercial CAPTCHAs (Turnstile / hCaptcha / GeeTest / Tencent / FunCaptcha).
- De-virtualizing native PE/ELF binaries (JavaScript/WASM only).
- Symbolic execution over arbitrary JS (no z3/angr).
- Static JSVMP decompilation (use dynamic harvesting in Q5).
- Built-in protobuf decoders for gRPC-Web (capture bytes and decode in `run.py`).

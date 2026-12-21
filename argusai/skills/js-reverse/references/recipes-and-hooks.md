# JS Reverse — Dynamic Recipes, Hosted Runtime & WASM Reference

Read this reference via `skill_read_resource(name="js-reverse", path="references/recipes-and-hooks.md")` when installing browser hook recipes, debugging JSVMP/obfuscated bundles in the hosted Node runtime, reproducing crypto chains, intercepting transports, or disassembling WASM.

## Built-in Hook Recipes

1. Call `reverse_recipe_list()` to inspect all available recipes. Common IDs:
   - `canvas_fingerprint`, `canvas_fingerprint_spoof`, `audio_fingerprint`, `webdriver` — anti-bot probes.
   - `mouse_trajectory` — mouse-move trajectory recorders.
   - `signed_header`, `signed_cookie`, `eval_harvest` — dynamic signing and runtime code generation.
   - `location_host_getter` — origin checks.
   - `websocket`, `fetch`, `eventsource` — transport interception.
   - `webassembly_compile` — captures `WebAssembly.compile/instantiate/(*)Streaming` ArrayBuffers into `globalThis.__argusai_wasm_samples` for `browser_save_wasm`.
   - `vm_dispatcher_trace` — instruments JSVMP switch dispatchers.
2. Call `reverse_recipe_apply(job_id, recipe_id)` to persist hooks into `job.json`.
3. Call `browser_hook_reattach(job_id)` to inject into the live browser (attach mode).
4. Drive the page (`browser_use_tab` click / reload / submit).
5. Call `browser_hook_drain(job_id)` then `reverse_hook_hits(job_id, hook_id, tail=200)`.
6. Feed captured fetch/XHR/WS/SSE flows back into `api_inventory_build` and `business_surface_extract`.

### Custom Hooks

- `browser_hook_function(job_id, target='window._sign')` — records `args`, `return`, `stack`, `duration`. Supports `replace_return_src` and `filter_src`.
- `browser_hook_property(job_id, target='navigator.webdriver')` — records get/set; supports `replace_get_src`.
- Manage with `browser_hook_list(job_id)`, `browser_hook_remove(job_id, hook_id)`, and `js_hook_template_generate(...)`.

## Signed Request Replay

1. Save baseline HTTP request as a case artifact.
2. Call `js_signature_oracle_plan(job_id=..., request_artifact_ref=..., signature_fields='sign,timestamp,nonce')`.
3. Apply fetch/XHR/crypto recipes, drive page, `browser_hook_drain`.
4. Persist samples via `reverse_oracle_add(stage='signature')`.
5. Mutate with `web_request_mutate`, regenerate signature from oracle or `js_runtime_call`, replay via `web_request_replay`, compare with `web_response_diff`, attach via `evidence_add`.

## Reproducing Crypto (Python-first)

1. `js_crypto_detect(code=..., source_url=...)` — identify AES / HMAC / RSA / SM4 / DJB2 / MD5 chains.
2. Capture one `(input, output)` pair via `browser_trace_crypto(url=...)` or hook drain.
3. Verify with `crypto_reproduce(algorithm='aes-cbc', direction='encrypt', key=..., iv=..., data=..., expected=...)` (`xor | aes-cbc | aes-ecb | aes-ctr | aes-gcm | des-cbc | des-ecb | 3des-cbc | 3des-ecb | rc4 | hmac-sha256 | hmac-sha1 | hmac-sha512 | hmac-md5 | sha256 | sha1 | sha512 | md5`).
4. Cross-check single steps with `hash_text` / `hmac_text`. For layered chains, verify each layer independently.

## Hosted Node Runtime & Anti-Detection

- One-shot: `run_node_script(path=<bundle.js>, mode='script')` (set `globalThis.__result = ...`), `run_node_script(source=<js>, mode='eval')`, or `run_js_function(source=<js>, function_name='entryFn', args=[...])`.
- Iterative debugging (large bundles / JSVMP):
  1. `js_runtime_create(session_id='target-main', env='browser', page_url='https://target/login')`
  2. `js_runtime_load(session_id='target-main', path='<sandbox>/bundle.deob.js')`
  3. `js_runtime_sources(session_id='target-main')`
  4. `js_runtime_patch(session_id='target-main', source_id='src-1', mode='string'|'regex'|'offset', ...)` + inspect `js_runtime_patches`
  5. `js_runtime_instrument(...)` / `js_runtime_hook(...)`
  6. `js_runtime_call(...)` / `js_runtime_eval(...)`
  7. `js_runtime_drain(...)` → `reverse_oracle_add(...)`
  8. `python_reproducer_verify(job_id=..., script_path='reproducer.py', stage='...')`
- Anti-Node checks: pass `env='browser', page_url='...'` (and deterministic `profile_json` from `js_runtime_sample_profile` if Canvas/WebGL/Audio is sniffed). Escalate to `sandbox_eval_js` only for real DOM layout/parsing.

## Transport Interception

- **WebSocket**: `websocket_handshake_probe` → `websocket` recipe → drain → `websocket_replay_plan`.
- **EventSource / SSE**: `eventsource` recipe.
- **gRPC-Web**: `grpc_web_analyze` + `protobuf_field_preview`; port decoders into `run.py`.
- **TLS / HTTP2 fingerprint (JA3, Akamai)**: use `http_curl` / `http_request_impersonate`.

## WASM Workflow (Disk-first)

1. `reverse_recipe_apply(job_id, recipe_id='webassembly_compile')` → `browser_hook_reattach(job_id)` → trigger load.
2. `browser_save_wasm(out_path='<sandbox>/<name>.wasm', expression='globalThis.__argusai_wasm_samples[0]')`.
3. Pure Python triage first: `wasm_inspect(path=...)`, `wasm_strings(path=..., kind='data')`, `wasm_call_graph(path=...)`.
4. Install/use WABT on demand (`runtime_install(runtime='wabt')`): `wasm_disassemble(path=...)`, `wasm_decompile(path=...)`.
5. Toolchains: `env._emscripten_*` (Emscripten), `__wbindgen_*` (Rust), `runtime.*` + `syscall/js.*` (Go), otherwise AssemblyScript/hand-written.
6. Read large WAT/decompiled files with `grep_text` / `read_text_file(offset=..., limit=200)`.

## Standalone Python PoC Delivery

Call `create_python_poc(out_dir='', title=..., description=..., walkthrough=..., run_py=..., requirements=[...], usage_args=...)` to write `run.py + requirements.txt + README.md` into the session sandbox. Save job-level conclusions with `reverse_finding_add` and per-step reproducers with `reverse_reproduce_add`.

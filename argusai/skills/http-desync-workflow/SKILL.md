---
name: http-desync-workflow
description: Use for HTTP request smuggling (CL.TE, TE.CL, H2 downgrade), web cache poisoning, and parser-differential validation under explicit authorization.
trigger-keywords:
  - "\\b(desync|smuggling|cl\\.te|te\\.cl|h2\\.cl|cache poison|http parser)\\b"
  - "请求走私|缓存投毒|协议降级"
trigger-tools:
  - cache_poison_probe
  - http_desync_probe
  - raw_http_send
---

## HTTP Desync & Cache Poisoning Workflow

Protocol-layer probes are noisy and environment-sensitive. Keep volume minimal, stay strictly within scope, and **never** queue requests that poison shared traffic for other users.

### 1. Recon & safe header checks
1. Confirm the target reverse-proxy/CDN chain (HTTP/2 frontend → HTTP/1.1 backend, cache headers like `Age`, `X-Cache`, `Via`, `CF-Cache-Status`).
2. Start with low-risk `cache_poison_probe` header/unkeyed-input reflection checks using a **unique cache-buster query param** so real users are never affected.
3. Record baseline status, headers, timing, and `Vary` / cache-key behavior via `artifact_add`.

### 2. Smuggling / downgrade checks (explicit confirmation required)
1. Run `http_desync_probe` only after explicit confirmation and scope verification.
2. Use `raw_http_send` for single crafted differential requests when confirming parser behavior (`CL.TE`, `TE.CL`, `TE.TE` obfuscation, or `H2.CL` / `H2.TE` downgrade).
3. Prefer **timing-based / self-contained benign probes** (e.g. harmless 404/prefix check on a cache-busted path) over destructive request queues.

### 3. False-positive guard
- Network jitter, WAF resets, and idle keep-alive timeouts mimic timing differentials. Reproduce any signal at least twice with a matching **control request** before classifying as `suspect` or `confirmed`.
- Never claim cache poisoning from reflection alone — confirm the unkeyed input is **actually served from cache** on a follow-up clean request without the trigger header.

### 4. Evidence & closure
- Attach raw request bytes, response excerpts, cache/proxy chain notes, and control-vs-probe timings with `artifact_add` + `evidence_add`.
- Update the node in `target_map_upsert` with exact status (`confirmed` / `suspect` / `clean`).

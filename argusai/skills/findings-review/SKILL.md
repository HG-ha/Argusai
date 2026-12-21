---
name: findings-review
description: Triage, deduplicate, calibrate severity, eliminate false positives, and clearly present scan or audit findings. Use when reviewing results, vulnerabilities, or audit summaries.
trigger-keywords:
  - "\\b(findings?|triage|false positive|severity|scan results?|vuln summary)\\b"
  - "漏洞复核|误报|定级|扫描结果|发现汇总|报告梳理"
trigger-tools:
  - get_task_detail
  - get_task_findings
  - analyze_findings
  - get_finding_detail
---

## Findings Review & Triage

1. Call `get_task_detail` for the severity overview. Report exact counts: `X findings: N critical, M high, P medium, Q low, R info`.
2. Call `analyze_findings` for structured grouping; present `critical` / `high` first, and separate confirmed findings from discovery leads.
3. For each specific finding, call `get_finding_detail` and explain clearly: **what it is → concrete impact → reproducible PoC → minimal fix** (reference CWE when relevant).

### False-positive & calibration checklist
Before presenting any issue as **confirmed**:
- **SPA / catch-all fallback check**: verify an API `200 OK` returns real JSON/data, not `index.html` or a generic error wrapper.
- **Control comparison**: confirm probe vs clean/negative baseline differs meaningfully (status, body semantics, timing repeated ≥ 2×).
- **Ignored-parameter check**: verify the parameter actually enters backend logic (e.g. `audit-logs?q=` returning unchanged results is *ignored*, not a proven SQLi negative).
- **Status discipline**: classify strictly into **confirmed** (reproduced with artifact/evidence refs), **suspect** (strong lead, missing one verification step), or **clean / not reproducible**.
- **Impact-based severity**: downgrade purely informational headers, public policy text, or unexploitable reflections; tie `critical` / `high` to real unauthorized data access, state change, account takeover, or code execution.

### Metadata & closure
- Treat `kind=discovery` as a lead; follow `recommended_tools` / `next_actions` before claiming exploitability.
- Prefer `artifact_refs` / `evidence_ref` over prose summaries. Attach decisive proof to the case (`artifact_add` + `evidence_add`) and sync status via `target_map_upsert`.
- Call out systemic patterns (e.g. missing hardening headers across all endpoints, repeated hardcoded secrets, missing tenant checks across a route group).
- Recommend remediation order (fix critical/high first, re-run `rescan_task`, verify with passive proxy/runtime checks) in the user's language with real titles, URLs, and severities.

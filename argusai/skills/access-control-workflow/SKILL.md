---
name: access-control-workflow
description: Use for IDOR, BOLA/BFLA, horizontal/vertical privilege escalation, multi-tenant isolation, and business state-machine authorization testing.
trigger-keywords:
  - "\\b(idor|bola|bfla|access control|privilege escalation|multi[- ]?tenant|tenant isolation|authz)\\b"
  - "越权|水平越权|垂直越权|多租户|访问控制|未授权"
trigger-tools:
  - idor_compare_request
  - auth_matrix_from_vault
  - role_matrix_probe
  - business_state_probe
  - session_vault_save
---

## Access Control Workflow

Test authorization with **real role pairs** whenever authorized credentials exist. Without two distinct principals, only report predictable IDs or missing auth signals as *suspected leads*.

### 1. Prepare identities and baseline
1. Create or select a case (`case_create` / `case_get`) and read `target_map_get`.
2. Save each role in `session_vault_save` (`anonymous`, `user_a`, `user_b`, `tenant_b`, `admin`).
3. Inventory auth headers, cookies, bearer tokens, and CSRF tokens with `auth_session_inventory` / `session_vault_list`.
4. Map object identifiers across **all** carriers: URL path segments, query parameters, JSON body fields (`user_id`, `org_id`, `tenant_id`, `project_id`, `owner_id`), headers, and filenames/keys.

### 2. Core test matrix
| Check | Control A (expected allow) | Control B (expected deny) | Tool |
|---|---|---|---|
| Horizontal (IDOR/BOLA) | `user_a` reads/edits `obj_a` | `user_b` accesses `obj_a` | `idor_compare_request` |
| Vertical (BFLA) | `admin` calls privileged route | `user_a` / `anonymous` calls same route | `auth_matrix_from_vault` / `role_matrix_probe` |
| Multi-tenant | `tenant_a` lists/queries resource | `tenant_a` passes `tenant_b` ID or omits filter | `idor_compare_request` |
| Bulk / list / export | Scoped pagination / export | Swap IDs, filters, or export job IDs across users | `web_request_mutate` + `web_request_replay` |
| Workflow state machine | Legitimate step order | Replay, skip step, duplicate submit, swap object ID mid-flow | `business_state_probe` |

### 3. False-positive triage (mandatory)
Before calling an issue `confirmed`:
- Confirm the response is **real object data or an actual state change** — not a generic HTTP `200` SPA `index.html` fallback, empty list, or ignored query parameter.
- Verify **negative control**: send an invalid/nonexistent ID (`obj_nonexistent`) and compare status, content-type, length, and JSON keys.
- For mutating endpoints, stop as soon as one harmless reversible marker confirms state change; never delete real data or escalate live accounts.
- Note alternate backends (e.g. local admin vs official admin APIs) separately — never assume auth rules are identical across them.

### 4. Evidence & Target Map closure
- Attach baseline (owner), unauthorized request/response, and negative control via `artifact_add`.
- Record verdict with `evidence_add(kind='finding'|'http')` naming exact roles, original/target IDs, status/length/body diffs, and minimal replay steps.
- Update endpoint status (`confirmed` / `suspect` / `clean`) via `target_map_upsert`.

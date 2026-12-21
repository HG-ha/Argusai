---
name: identity-workflow
description: Use for authentication, session management, CORS, CSRF, OAuth/OIDC, SAML, JWT, password-reset, and MFA security analysis and PoC validation.
trigger-keywords:
  - "\\b(cors|csrf|oauth|oidc|saml|jwt|session|sso|mfa|password reset)\\b"
  - "认证|鉴权|单点登录|令牌|会话|跨域|重置密码"
trigger-tools:
  - cors_matrix_probe
  - cors_exploit_verify
  - csrf_poc_generate
  - oauth_flow_analyze
  - jwt_attack_surface
  - saml_surface_analyze
---

## Identity & Session Workflow

1. Create or reuse a case and recover known auth flows with `target_map_get`. Attach login/redirect/token flows as artifacts.
2. Save named role sessions via `session_vault_save` (`anonymous`, `user_a`, `user_b`, `admin`) and inspect cross-role behavior with `auth_matrix_from_vault`.

### Protocol-specific checks

#### CORS
- Start with `cors_matrix_probe` to flag origin reflection / wildcard / null-origin candidates.
- Header reflection alone is **only a lead**. Verify readability on a sensitive authenticated endpoint with `cors_exploit_verify` (prefer an attached real browser session; if passing a scoped `cookie`, state that SameSite is simulated).
- Confirmed CORS requires `readable=true`, credentials allowed, and sensitive response data.
- Never use `create_poc_page`, `open_poc_page`, or a `file://` HTML page to prove CORS (`Origin: null` only tests the null-origin edge case after an `http(s)` attacker-origin check).

#### CSRF
- Check state-changing endpoints for missing/unvalidated anti-CSRF token, Content-Type relaxation, `GET`-accepted mutations, and SameSite cookie attributes.
- Generate a minimal PoC with `csrf_poc_generate` and confirm the endpoint actually mutates state under ambient credentials.

#### OAuth / OIDC
- Analyze authorization/callback URLs with `oauth_flow_analyze`: `redirect_uri` exact-match validation, `state` binding, `nonce`, PKCE (`code_challenge_method=S256`), and `response_type`.
- Verify code/token replay, mix-up across IdPs, and account-linking confusion with non-destructive test accounts.

#### JWT
- Run `jwt_attack_surface` — decodability or missing encryption alone is **not** a vulnerability.
- Check `alg=none` rejection, RS/HS key confusion (only when public key is legitimately exposed), `kid`/`jku`/`x5u` injection leads, expiration/issuer/audience checks, and server-side revocation on logout.

#### SAML
- Run `saml_surface_analyze`; verify signature enforcement, audience/recipient/destination validation, replay windows, and XML comment/canonicalization edge cases using real flows before claiming impact.

#### Password reset / MFA / Session lifecycle
- Verify token entropy, single-use invalidation, host-header poisoning resistance in reset links, rate limits, session rotation on login/privilege change, and server-side logout invalidation.

### Evidence bar
Connect every protocol weakness to concrete impact (data read, account takeover, state change, or auth bypass). Attach redirect chains, requests, responses, and PoCs with `artifact_add` + `evidence_add`, and update `target_map_upsert` (`confirmed` / `suspect` / `clean`).

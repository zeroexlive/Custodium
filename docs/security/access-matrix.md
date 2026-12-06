# API Access Matrix (Phase 13)

Tenant context is always derived from the authenticated identity,
never from request bodies. Route count at Phase 13 baseline: 101.

| Surface | Auth | Scope / role rule |
|---|---|---|
| `POST /auth/login`, `/auth/2fa/verify` | Public + throttle | Generic errors; TOTP challenge when enabled |
| `POST /auth/password-reset/*`, `/auth/activate`, `/auth/verify-email` | Public, single-use hashed token | Generic reset response; atomic consume |
| `GET /me`, `/auth/2fa/setup|enable|disable`, `/auth/step-up`, `/auth/password/change`, `/auth/sessions*`, `/auth/logout` | Dashboard bearer | Own account only; staff without TOTP restricted to this surface |
| `POST/GET /admin/customers`, resend-invitation | Dashboard bearer | Staff/superuser only |
| `POST /admin/customers/{id}/disable|enable` | Dashboard bearer + step-up | Staff/superuser; self-disable refused; audited |
| Organizations/projects/team | Dashboard bearer | Membership-derived; write roles owner/administrator/developer |
| API keys create/rotate/revoke | Dashboard bearer | Project membership + write role; cross-tenant = 404 |
| Machine endpoints (wallets, withdrawals, sweeps, webhooks, balances, lookup, registries) | HMAC API key or dashboard (AnyAuth where documented) | Per-endpoint scopes (`read`, `wallets:write`, `withdrawals:write`, `sweeps:write`, …); IP allowlist (CIDR, proxy-aware); expiry; nonce replay protection |
| Withdrawal approve/reject/refund, policy | Dashboard bearer | Approver roles; maker-checker (Phase 15 hardens) |
| Sweep destination endpoint/static destinations | Dashboard bearer | Owner/administrator; destination never accepted in sweep requests |
| Operator platform halt | Dashboard bearer | Staff only |
| Audit log/export, support lookup | Dashboard bearer | Tenant-scoped; support lookup staff only |
| `GET /healthz`, `/readyz` | Public | No tenant data |

Negative coverage: cross-tenant org/project/key visibility,
cross-tenant key rotate/revoke (404), foreign session revoke
(404), non-admin customer creation (403), staff-without-MFA
restriction (401 outside enrolment surface), replayed HMAC nonce,
stale HMAC timestamp, revoked/expired keys, IP allowlist denial.

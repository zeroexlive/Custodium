# Security Policy

Custodium is custody infrastructure under active development and is **not
production-ready**. Production signing is disabled and every chain is
BLOCKED by the release gates in `governance/release-gates.json`
(see `docs/operations/release-governance.md`). Do not operate it with
real funds.

## Reporting a vulnerability

Report suspected vulnerabilities **privately** to the repository owner
(GitHub: `zeroexlive`) — do not open a public issue, PR, or discussion
for an exploitable flaw, and do not include share material, credentials,
or tenant data in any report. Include: affected component/version
(commit), reproduction steps with synthetic data only, impact, and any
suggested remediation.

Scope: this repository's backend, dashboard, SDKs, and Rust signer
service. Out of scope: third-party services, social engineering, and
testing against any deployment you do not own. There is currently no
bug-bounty program; no payment is promised.

Response targets (planning targets, not SLAs): acknowledge within
5 business days; severity assessment and remediation plan within
15 business days for critical/high reports. Coordinated disclosure:
please allow remediation and retest before public disclosure; upstream
library findings follow the upstream project's disclosure policy.

Safe harbor: good-faith research within this scope, using synthetic
data and your own deployment, will not be treated as hostile. Do not
access other tenants' data, degrade shared infrastructure, or attempt
to move real funds.

## Security model

The authoritative documents are:

- `docs/security/threat-model.md` — STRIDE threat model and residual risks
- `docs/security/tenant-isolation.md`
- `docs/security/incident-response.md`
- `docs/mpc/signer-security.md` — signing policy and intent binding
- `docs/api/authentication.md` — dashboard + HMAC machine authentication
- `docs/operations/release-governance.md` — release gates; nothing is
  Security Reviewed or Production Approved

Key invariants: threshold signing only (never a reconstructed private
key), independent signer policy verification, append-only double-entry
ledger, tenant isolation at every layer, and sweep destinations resolved
only from a tenant's registered HTTPS endpoint or registered static
destination — never from requests or local configuration.

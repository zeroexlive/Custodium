# Custodium Python SDK

Installable server-to-server client for the Custodium WaaS API
(Phase 17). Stdlib only; Python ≥ 3.11.

```bash
pip install ./packages/sdk/python   # or from a built wheel/sdist
```

```python
from custodium_sdk import CustodiumClient, verify_webhook

client = CustodiumClient(
    "https://api.custodium.example/api/v1",
    api_key_id="ck_…",          # from the console
    api_secret="…",             # shown once; keep server-side only
)
print(client.whoami())
withdrawal = client.create_withdrawal(
    wallet_id="…", network="ethereum", asset_id="…",
    destination_address="0x…", amount="250000",  # integer base units
)
```

- HMAC-SHA256 canonical signing matches
  `docs/api/hmac-test-vectors.md` (verified in tests).
- Amounts are integer base-unit **strings**; floats are refused.
- Retries only for idempotent requests (GET or an idempotency key),
  on 429/5xx/transport errors with backoff; fresh nonce per attempt.
- Errors: `AuthenticationError`, `NotFoundError`, `ConflictError`,
  `ValidationError`, `RateLimitError`, `ServerError`, each with
  `status`, `detail`, `correlation_id`.
- `verify_webhook(secret, signature_header, raw_body)` verifies
  `WaaS-Signature` deliveries against the raw bytes.
- The SDK holds no custody keys and cannot sign chain transactions.
  Production signing remains gated off platform-side.

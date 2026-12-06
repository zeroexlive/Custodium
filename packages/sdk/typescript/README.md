# Custodium TypeScript SDK

Server-side client for the Custodium WaaS API (Phase 17). Node ≥ 20.
Never ship API secrets to browsers.

```bash
npm install ./packages/sdk/typescript   # after `npm run build`
```

```ts
import { CustodiumClient, verifyWebhook } from '@custodium/sdk'

const client = new CustodiumClient({
  baseUrl: 'https://api.custodium.example/api/v1',
  apiKeyId: 'ck_…',
  apiSecret: '…', // shown once; server-side only
})
const withdrawal = await client.createWithdrawal({
  wallet_id: '…', network: 'ethereum', asset_id: '…',
  destination_address: '0x…',
  amount: '250000', // integer base units — string, never Number
})
```

HMAC canonical signing matches `docs/api/hmac-test-vectors.md`;
retries only for idempotent requests; typed error taxonomy with
correlation ids; `verifyWebhook` checks `WaaS-Signature` over raw
bytes. No custody keys, no chain signing. Production signing
remains gated off platform-side.

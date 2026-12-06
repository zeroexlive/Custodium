import assert from 'node:assert/strict'
import { existsSync, readFileSync } from 'node:fs'
import test from 'node:test'
import {
  ConflictError, CustodiumClient, signRequest, verifyWebhook,
} from '../src/index.js'

test('HMAC vectors match the platform scheme', () => {
  assert.equal(
    signRequest('test-secret-for-vectors', 'POST', '/api/v1/withdrawals',
      '1790000000', 'vector-nonce-1', '{"wallet_id":"wal_example","amount":"1000"}'),
    'dd03ad097b410325af8b78f17ef17a0f580059f1fa14fb2bd2b70631c2d215e3',
  )
  assert.equal(
    signRequest('test-secret-for-vectors', 'GET',
      '/api/v1/wallets?project_id=proj_example', '1790000100', 'vector-nonce-2', ''),
    'd4323beb307ca673c5ea7b4c88fff7854b8ddccc2d9fa69d4cdf9fe9d12d27f3',
  )
})

test('webhook vector verifies and replay window is enforced', () => {
  const header = 't=1790000000,v1=bc211a39537d1a2ef87299dd139aee3507b2026c4346927c26431e9fb7604161'
  assert.equal(verifyWebhook('whsec_example', header, '{"id":"evt"}', { now: 1790000000 }), true)
  assert.equal(verifyWebhook('whsec_example', header, '{"id":"evt"}', { now: 1790001000 }), false)
})

test('signed withdrawal request; float amounts refused', async () => {
  let seenUrl = ''
  let seenHeaders: Record<string, string> = {}
  let seenBody = ''
  const client = new CustodiumClient({
    baseUrl: 'https://api.example/api/v1',
    apiKeyId: 'ck_test',
    apiSecret: 'secret',
    sleep: async () => {},
    fetchFn: (async (url: string, init: RequestInit) => {
      seenUrl = String(url)
      seenHeaders = init.headers as Record<string, string>
      seenBody = String(init.body)
      return new Response(JSON.stringify({ id: 'wd1', amount: '250000' }), { status: 201 })
    }) as typeof fetch,
  })
  const out = await client.createWithdrawal({
    wallet_id: 'w1', network: 'ethereum', asset_id: 'a1',
    destination_address: '0xabc', amount: '250000', idempotencyKey: 'k1',
  })
  assert.equal(out.id, 'wd1')
  assert.ok(seenUrl.endsWith('/api/v1/withdrawals'))
  assert.equal(seenHeaders['Idempotency-Key'], 'k1')
  assert.equal(
    seenHeaders['X-Signature'],
    signRequest('secret', 'POST', '/api/v1/withdrawals',
      seenHeaders['X-Timestamp'], seenHeaders['X-Nonce'], seenBody),
  )
  assert.throws(() => client.createWithdrawal({
    wallet_id: 'w1', network: 'ethereum', asset_id: 'a1',
    destination_address: '0xabc', amount: '1.5',
  }))
})

test('error taxonomy carries correlation id', async () => {
  const client = new CustodiumClient({
    baseUrl: 'https://api.example/api/v1',
    apiKeyId: 'ck_test',
    apiSecret: 'secret',
    sleep: async () => {},
    fetchFn: (async () => new Response(
      JSON.stringify({ detail: 'conflict', correlation_id: 'c9' }), { status: 409 },
    )) as typeof fetch,
  })
  await assert.rejects(
    client.createWithdrawal({
      wallet_id: 'w1', network: 'ethereum', asset_id: 'a1',
      destination_address: '0xabc', amount: '10', idempotencyKey: 'k',
    }),
    (error: unknown) => error instanceof ConflictError && error.correlationId === 'c9',
  )
})

test('OpenAPI contract covers the SDK surface', () => {
  // Source layout: tests/ -> packages/contracts. Compiled layout:
  // dist-tests/tests/ needs one more level.
  const candidates = [
    '../../../contracts/openapi/openapi.json',
    '../../../../contracts/openapi/openapi.json',
  ].map((rel) => new URL(rel, import.meta.url))
  const contract = candidates.find((url) => existsSync(url)) ?? candidates[0]
  const schema = JSON.parse(readFileSync(contract, 'utf8')) as {
    info: { version: string }
    paths: Record<string, unknown>
  }
  for (const path of [
    '/api/v1/machine/whoami', '/api/v1/networks', '/api/v1/assets',
    '/api/v1/wallets', '/api/v1/withdrawals', '/api/v1/transactions/lookup',
  ]) {
    assert.ok(path in schema.paths, path)
  }
  assert.equal(schema.info.version, '1.0.0')
})

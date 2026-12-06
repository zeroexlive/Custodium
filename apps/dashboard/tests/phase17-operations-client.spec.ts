import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '@/api/client'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status, headers: { 'Content-Type': 'application/json' },
  })
}

function captureFetch(responseBody: unknown = {}) {
  const fetchMock = vi.fn(async () => jsonResponse(responseBody))
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function lastCall(fetchMock: ReturnType<typeof vi.fn>): [string, RequestInit] {
  return fetchMock.mock.calls[fetchMock.mock.calls.length - 1] as unknown as [string, RequestInit]
}

describe('Phase 17 operations console endpoints (client)', () => {
  beforeEach(() => { vi.restoreAllMocks() })

  it('policy rule sets: list, create, activate, rollback, simulate', async () => {
    const fetchMock = captureFetch([])
    await api.listPolicyRuleSets('p1')
    expect(lastCall(fetchMock)[0]).toBe('/api/v1/projects/p1/policy-rule-sets')

    await api.createPolicyRuleSet('p1', {
      scope: 'project',
      rules: [{ id: 'r1', action: 'approval_quorum', approvals_required: 1 }],
    })
    expect(lastCall(fetchMock)[1].method).toBe('POST')

    await api.activatePolicyRuleSet('p1', 'rs1')
    expect(lastCall(fetchMock)[0]).toBe('/api/v1/projects/p1/policy-rule-sets/rs1/activate')

    await api.rollbackPolicyRuleSet('p1', 'rs1')
    expect(lastCall(fetchMock)[0]).toBe('/api/v1/projects/p1/policy-rule-sets/rs1/rollback')

    await api.simulatePolicy('p1', {
      wallet_id: 'w1', network: 'ethereum', asset_id: 'a1', amount: '1000',
    })
    expect(lastCall(fetchMock)[0]).toBe('/api/v1/projects/p1/policy-simulate')
    expect(JSON.parse(String(lastCall(fetchMock)[1].body)).amount).toBe('1000')
  })

  it('scoped halts: list, create, release with reason', async () => {
    const fetchMock = captureFetch([])
    await api.listScopedHalts('p1')
    expect(lastCall(fetchMock)[0]).toBe('/api/v1/projects/p1/scoped-halts')

    await api.createScopedHalt('p1', { scope: 'project', reason: 'drill' })
    expect(JSON.parse(String(lastCall(fetchMock)[1].body))).toEqual({
      scope: 'project', reason: 'drill',
    })

    await api.releaseScopedHalt('h1', 'drill complete')
    expect(lastCall(fetchMock)[0]).toBe('/api/v1/scoped-halts/h1/release')
    expect(JSON.parse(String(lastCall(fetchMock)[1].body))).toEqual({
      active: false, reason: 'drill complete',
    })
  })

  it('treasury batches and intent bundle and reconciliation', async () => {
    const fetchMock = captureFetch([])
    await api.listTreasuryBatches('p1')
    expect(lastCall(fetchMock)[0]).toBe('/api/v1/projects/p1/treasury-batches')

    await api.createTreasuryBatch('p1', ['w1', 'w2'], 'morning')
    expect(JSON.parse(String(lastCall(fetchMock)[1].body))).toEqual({
      withdrawal_ids: ['w1', 'w2'], label: 'morning',
    })

    await api.approveTreasuryBatch('p1', 'b1')
    expect(lastCall(fetchMock)[0]).toBe('/api/v1/projects/p1/treasury-batches/b1/approve')

    await api.attachIntentBundle('wd1', { operation_id: 'wd1' },
      [{ authority_id: 'a1', signature: 'sig' }])
    expect(lastCall(fetchMock)[0]).toBe('/api/v1/withdrawals/wd1/intent-bundle')

    await api.getReconciliation('p1', 'wal1', 'ethereum')
    expect(lastCall(fetchMock)[0]).toBe(
      '/api/v1/projects/p1/reconciliation?wallet_id=wal1&network=ethereum')
  })

  it('wallet purpose and group label are sent on create', async () => {
    const fetchMock = captureFetch({})
    await api.createWallet({
      project_id: 'p1', label: 'payouts', purpose: 'payout', group_label: 'eu',
    })
    expect(JSON.parse(String(lastCall(fetchMock)[1].body))).toMatchObject({
      purpose: 'payout', group_label: 'eu',
    })
  })
})

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import { api } from '@/api/client'
import Button from '@/components/ui/Button.vue'
import Input from '@/components/ui/Input.vue'
import Card from '@/components/ui/Card.vue'
import Badge from '@/components/ui/Badge.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import { useAuthStore } from '@/stores/auth'

/** Phase 17 operations console: every control here calls a real
 * authorized backend endpoint. Sensitive mutations (policy
 * activation, halts, treasury approval, intent bundles) require a
 * fresh step-up, collected below and never stored. Amounts are
 * integer base-unit strings, displayed exactly. */
const client = useQueryClient()
const auth = useAuthStore()
const projectId = ref('')
const notice = ref('')
const errorText = ref('')

const projects = useQuery({ queryKey: ['projects'], queryFn: api.listProjects })
const enabled = computed(() => projectId.value !== '')
const wallets = useQuery({
  queryKey: computed(() => ['wallets', projectId.value]),
  queryFn: () => api.listWallets({ project_id: projectId.value }),
  enabled,
})
const networks = useQuery({ queryKey: ['networks'], queryFn: api.listNetworks })
const assets = useQuery({ queryKey: ['assets'], queryFn: api.listAssets })
const withdrawals = useQuery({
  queryKey: computed(() => ['withdrawals', projectId.value]),
  queryFn: () => api.listWithdrawals(projectId.value),
  enabled,
})
const ruleSets = useQuery({
  queryKey: computed(() => ['policy-rule-sets', projectId.value]),
  queryFn: () => api.listPolicyRuleSets(projectId.value),
  enabled,
})
const halts = useQuery({
  queryKey: computed(() => ['scoped-halts', projectId.value]),
  queryFn: () => api.listScopedHalts(projectId.value),
  enabled,
})
const batches = useQuery({
  queryKey: computed(() => ['treasury-batches', projectId.value]),
  queryFn: () => api.listTreasuryBatches(projectId.value),
  enabled,
})

const pending = computed(() =>
  (withdrawals.data.value ?? []).filter((w) => w.status === 'pending_policy'))
const approvedUnbatched = computed(() =>
  (withdrawals.data.value ?? []).filter((w) => w.status === 'approved' && !w.batch_id))

function fail(e: unknown): void {
  errorText.value = e instanceof Error ? e.message : 'Request failed'
}
function done(message: string): void {
  notice.value = message
  errorText.value = ''
  void client.invalidateQueries()
}

// Step-up (password + optional TOTP), held only in memory.
const stepUpPassword = ref('')
const stepUpCode = ref('')
async function withStepUp<T>(action: () => Promise<T>): Promise<T> {
  if (!stepUpPassword.value) throw new Error('Enter your password for step-up first')
  await api.stepUp(stepUpPassword.value, stepUpCode.value || undefined)
  stepUpPassword.value = ''
  stepUpCode.value = ''
  return action()
}

const decide = useMutation({
  mutationFn: (args: { id: string; decision: 'approve' | 'reject' }) =>
    args.decision === 'approve' ? api.approveWithdrawal(args.id) : api.rejectWithdrawal(args.id),
  onSuccess: () => done('Decision recorded.'),
  onError: fail,
})

// Intent bundle attach (opaque bundle from the approval domain).
const bundleWithdrawalId = ref('')
const bundleJson = ref('')
const attachBundle = useMutation({
  mutationFn: () => {
    const parsed = JSON.parse(bundleJson.value) as {
      intent: Record<string, unknown>
      approval_bundle: Record<string, unknown>[]
    }
    return withStepUp(() =>
      api.attachIntentBundle(bundleWithdrawalId.value, parsed.intent, parsed.approval_bundle))
  },
  onSuccess: (r) => done(`Intent bundle attached (${r.bound_intent_hash.slice(0, 12)}…).`),
  onError: fail,
})

// Policy rule sets.
const ruleScope = ref('project')
const ruleWalletId = ref('')
const rulesJson = ref('[{"id":"quorum","action":"approval_quorum","approvals_required":1}]')
const createRuleSet = useMutation({
  mutationFn: () => withStepUp(() => api.createPolicyRuleSet(projectId.value, {
    scope: ruleScope.value,
    rules: JSON.parse(rulesJson.value) as Record<string, unknown>[],
    wallet_id: ruleScope.value === 'wallet' ? ruleWalletId.value : '',
  })),
  onSuccess: () => done('Draft rule set created; a second operator must activate it.'),
  onError: fail,
})
const ruleSetAction = useMutation({
  mutationFn: (args: { id: string; action: 'activate' | 'rollback' }) => withStepUp(() =>
    args.action === 'activate'
      ? api.activatePolicyRuleSet(projectId.value, args.id)
      : api.rollbackPolicyRuleSet(projectId.value, args.id)),
  onSuccess: () => done('Rule set updated.'),
  onError: fail,
})

// Policy simulation.
const sim = ref({ wallet_id: '', network: '', asset_id: '', amount: '' })
const simResult = ref('')
const simulate = useMutation({
  mutationFn: () => api.simulatePolicy(projectId.value, { ...sim.value }),
  onSuccess: (r) => {
    simResult.value = `${r.action} — approvals: ${r.approvals_required ?? 'legacy'}, ` +
      `fee ceiling: ${r.fee_ceiling ?? 'none'}, matched: ${r.matched_rule_ids.join(', ') || 'none'}`
    errorText.value = ''
  },
  onError: fail,
})
const simAssets = computed(() =>
  (assets.data.value ?? []).filter((a) => a.network === sim.value.network))

// Scoped halts.
const haltForm = ref({ scope: 'project', scope_id: '', reason: '' })
const createHalt = useMutation({
  mutationFn: () => withStepUp(() => api.createScopedHalt(projectId.value, { ...haltForm.value })),
  onSuccess: () => done('Halt raised.'),
  onError: fail,
})
const releaseReason = ref('')
const releaseHalt = useMutation({
  mutationFn: (id: string) => withStepUp(() => api.releaseScopedHalt(id, releaseReason.value)),
  onSuccess: () => done('Halt released.'),
  onError: fail,
})

// Treasury batches.
const batchLabel = ref('')
const batchMembers = ref<string[]>([])
const createBatch = useMutation({
  mutationFn: () => api.createTreasuryBatch(projectId.value, batchMembers.value, batchLabel.value),
  onSuccess: () => { batchMembers.value = []; done('Batch created; a second operator must approve it.') },
  onError: fail,
})
const approveBatch = useMutation({
  mutationFn: (id: string) => withStepUp(() => api.approveTreasuryBatch(projectId.value, id)),
  onSuccess: () => done('Batch approved.'),
  onError: fail,
})

// Platform kill switch (staff only; server enforces).
const platformHalt = useQuery({
  queryKey: ['platform-halt'],
  queryFn: api.getPlatformHalt,
  enabled: computed(() => auth.isPlatformAdmin),
})
const platformHaltReason = ref('')
const setPlatformHalt = useMutation({
  mutationFn: (active: boolean) => api.setPlatformHalt(active, platformHaltReason.value),
  onSuccess: () => done('Platform halt updated.'),
  onError: fail,
})

// Finance journal CSV export (real API download).
const exportJournal = useMutation({
  mutationFn: () => api.exportJournalCsv(projectId.value),
  onSuccess: (csv) => {
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `journal-${projectId.value}.csv`
    link.click()
    URL.revokeObjectURL(url)
    done('Journal export downloaded.')
  },
  onError: fail,
})

// Reconciliation.
const recon = ref({ wallet_id: '', network: '' })
const reconResult = ref<Awaited<ReturnType<typeof api.getReconciliation>> | null>(null)
const runRecon = useMutation({
  mutationFn: () => api.getReconciliation(projectId.value, recon.value.wallet_id, recon.value.network),
  onSuccess: (r) => { reconResult.value = r; errorText.value = '' },
  onError: fail,
})
</script>

<template>
  <div class="space-y-6">
    <div>
      <h1 class="text-xl font-semibold">Operations</h1>
      <p class="text-sm text-ink-muted">
        Approvals, policy rule sets, scoped halts, treasury batches and
        reconciliation. Amounts are exact integer base units; asset
        identity is network + contract/mint, never symbol alone.
      </p>
    </div>
    <p v-if="notice" role="status" class="text-sm text-green-700 dark:text-green-400">{{ notice }}</p>
    <p v-if="errorText" role="alert" class="text-sm text-red-600">{{ errorText }}</p>

    <Card title="Project">
      <label for="ops-project" class="block text-sm font-medium">Project</label>
      <select id="ops-project" v-model="projectId" class="mt-1 w-full rounded-lg border px-3 py-2">
        <option value="">Select a project…</option>
        <option v-for="p in projects.data.value ?? []" :key="p.id" :value="p.id">
          {{ p.name }} ({{ p.environment }})
        </option>
      </select>
    </Card>

    <template v-if="projectId">
      <Card title="Step-up authentication">
        <p class="text-sm text-ink-muted">
          Required before policy, halt, treasury-approval and intent-bundle
          changes. Credentials are sent once and cleared.
        </p>
        <div class="mt-3 grid gap-3 md:grid-cols-2">
          <Input id="ops-stepup-password" v-model="stepUpPassword" label="Password" type="password" autocomplete="current-password" />
          <Input id="ops-stepup-code" v-model="stepUpCode" label="TOTP code (if enabled)" autocomplete="one-time-code" />
        </div>
      </Card>

      <Card title="Approvals queue">
        <EmptyState v-if="!pending.length" title="Nothing awaiting approval"
          description="Withdrawal requests in pending_policy will appear here with their policy trace." />
        <div v-else class="overflow-x-auto">
          <table class="w-full text-sm">
            <thead><tr class="text-left text-ink-muted">
              <th scope="col" class="py-1">Asset identity</th><th scope="col">Amount</th>
              <th scope="col">Destination</th><th scope="col">Policy</th>
              <th scope="col">Quorum</th><th scope="col">Expiry</th><th scope="col">Decision</th>
            </tr></thead>
            <tbody>
              <tr v-for="w in pending" :key="w.id" class="border-t align-top">
                <td class="py-2 font-mono text-xs">{{ w.asset }} · {{ w.asset_identity }}</td>
                <td class="font-mono">{{ w.amount }}</td>
                <td class="max-w-[200px] truncate font-mono text-xs">{{ w.destination_address }}</td>
                <td>
                  {{ w.policy_version || 'legacy' }}
                  <span class="block text-xs text-ink-muted">
                    fee ceiling {{ w.fee_max_amount ?? 'none' }} ·
                    intent {{ w.bound_intent_hash ? w.bound_intent_hash.slice(0, 12) + '…' : 'not attached' }} ·
                    bundle {{ w.approval_bundle_count ?? 0 }}
                  </span>
                  <details v-if="w.policy_decision">
                    <summary class="cursor-pointer text-xs">Decision trace</summary>
                    <pre class="max-w-md overflow-auto text-xs">{{ JSON.stringify(w.policy_decision, null, 2) }}</pre>
                  </details>
                </td>
                <td>{{ w.approvals_received }}/{{ w.approvals_required }}</td>
                <td>{{ w.approvals_expires_at ?? '—' }}</td>
                <td class="space-x-2 whitespace-nowrap">
                  <Button :disabled="decide.isPending.value" @click="decide.mutate({ id: w.id, decision: 'approve' })">Approve</Button>
                  <Button variant="secondary" :disabled="decide.isPending.value" @click="decide.mutate({ id: w.id, decision: 'reject' })">Reject</Button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="mt-4 space-y-3">
          <h3 class="text-sm font-medium">Attach bound intent + approval bundle</h3>
          <label for="ops-bundle-withdrawal" class="block text-sm font-medium">Withdrawal</label>
          <select id="ops-bundle-withdrawal" v-model="bundleWithdrawalId" class="w-full rounded-lg border px-3 py-2">
            <option value="">Select a withdrawal…</option>
            <option v-for="w in withdrawals.data.value ?? []" :key="w.id" :value="w.id">
              {{ w.asset }} {{ w.amount }} → {{ w.destination_address }} ({{ w.status }})
            </option>
          </select>
          <label for="ops-bundle-json" class="block text-sm font-medium">
            Intent bundle JSON from the independent approval domain
          </label>
          <textarea id="ops-bundle-json" v-model="bundleJson" rows="4"
            class="w-full rounded-lg border px-3 py-2 font-mono text-xs"
            placeholder='{"intent": {...}, "approval_bundle": [{"authority_id": "...", "signature": "..."}]}' />
          <Button :disabled="attachBundle.isPending.value || !bundleWithdrawalId" @click="attachBundle.mutate()">
            Attach intent bundle
          </Button>
        </div>
      </Card>

      <Card title="Policy rule sets">
        <EmptyState v-if="!(ruleSets.data.value ?? []).length" title="No rule sets"
          description="Legacy withdrawal policy applies until a rule set is activated." />
        <table v-else class="w-full text-sm">
          <thead><tr class="text-left text-ink-muted">
            <th scope="col" class="py-1">Version</th><th scope="col">Scope</th>
            <th scope="col">Status</th><th scope="col">Rules</th><th scope="col">Actions</th>
          </tr></thead>
          <tbody>
            <tr v-for="rs in ruleSets.data.value ?? []" :key="rs.id" class="border-t align-top">
              <td class="py-2 font-mono text-xs">{{ rs.version_label }}</td>
              <td>{{ rs.scope }}</td>
              <td><Badge :tone="rs.status === 'active' ? 'success' : 'neutral'">{{ rs.status }}</Badge></td>
              <td><details><summary class="cursor-pointer text-xs">{{ rs.rules.length }} rule(s)</summary>
                <pre class="max-w-md overflow-auto text-xs">{{ JSON.stringify(rs.rules, null, 2) }}</pre></details></td>
              <td class="space-x-2 whitespace-nowrap">
                <Button v-if="rs.status === 'draft'" :disabled="ruleSetAction.isPending.value"
                  @click="ruleSetAction.mutate({ id: rs.id, action: 'activate' })">Activate</Button>
                <Button variant="secondary" :disabled="ruleSetAction.isPending.value"
                  @click="ruleSetAction.mutate({ id: rs.id, action: 'rollback' })">Rollback draft</Button>
              </td>
            </tr>
          </tbody>
        </table>
        <div class="mt-4 grid gap-3 md:grid-cols-2">
          <div>
            <label for="ops-rule-scope" class="block text-sm font-medium">New draft scope</label>
            <select id="ops-rule-scope" v-model="ruleScope" class="mt-1 w-full rounded-lg border px-3 py-2">
              <option value="project">Project</option>
              <option value="organization">Organization</option>
              <option value="wallet">Wallet</option>
            </select>
          </div>
          <div v-if="ruleScope === 'wallet'">
            <label for="ops-rule-wallet" class="block text-sm font-medium">Wallet</label>
            <select id="ops-rule-wallet" v-model="ruleWalletId" class="mt-1 w-full rounded-lg border px-3 py-2">
              <option value="">Select a wallet…</option>
              <option v-for="w in wallets.data.value ?? []" :key="w.id" :value="w.id">{{ w.label }}</option>
            </select>
          </div>
        </div>
        <label for="ops-rules-json" class="mt-3 block text-sm font-medium">Rules JSON</label>
        <textarea id="ops-rules-json" v-model="rulesJson" rows="3"
          class="w-full rounded-lg border px-3 py-2 font-mono text-xs" />
        <Button class="mt-3" :disabled="createRuleSet.isPending.value" @click="createRuleSet.mutate()">
          Create draft rule set
        </Button>

        <h3 class="mt-6 text-sm font-medium">Simulate policy</h3>
        <div class="mt-2 grid gap-3 md:grid-cols-4">
          <div>
            <label for="ops-sim-wallet" class="block text-sm font-medium">Wallet</label>
            <select id="ops-sim-wallet" v-model="sim.wallet_id" class="mt-1 w-full rounded-lg border px-3 py-2">
              <option value="">Wallet…</option>
              <option v-for="w in wallets.data.value ?? []" :key="w.id" :value="w.id">{{ w.label }}</option>
            </select>
          </div>
          <div>
            <label for="ops-sim-network" class="block text-sm font-medium">Network</label>
            <select id="ops-sim-network" v-model="sim.network" class="mt-1 w-full rounded-lg border px-3 py-2">
              <option value="">Network…</option>
              <option v-for="n in networks.data.value ?? []" :key="n.slug" :value="n.slug">{{ n.name }}</option>
            </select>
          </div>
          <div>
            <label for="ops-sim-asset" class="block text-sm font-medium">Asset</label>
            <select id="ops-sim-asset" v-model="sim.asset_id" class="mt-1 w-full rounded-lg border px-3 py-2">
              <option value="">Asset…</option>
              <option v-for="a in simAssets" :key="a.id" :value="a.id">{{ a.symbol }}</option>
            </select>
          </div>
          <Input id="ops-sim-amount" v-model="sim.amount" label="Amount (base units)" />
        </div>
        <Button class="mt-3" variant="secondary" :disabled="simulate.isPending.value" @click="simulate.mutate()">
          Simulate
        </Button>
        <p v-if="simResult" role="status" class="mt-2 text-sm">{{ simResult }}</p>
      </Card>

      <Card title="Scoped halts">
        <EmptyState v-if="!(halts.data.value ?? []).length" title="No halts"
          description="Active and released halts affecting this project will appear here." />
        <table v-else class="w-full text-sm">
          <thead><tr class="text-left text-ink-muted">
            <th scope="col" class="py-1">Scope</th><th scope="col">Reason</th>
            <th scope="col">Active</th><th scope="col">Created</th><th scope="col">Action</th>
          </tr></thead>
          <tbody>
            <tr v-for="h in halts.data.value ?? []" :key="h.id" class="border-t">
              <td class="py-2">{{ h.scope }}<span class="block font-mono text-xs text-ink-muted">{{ h.scope_id }}</span></td>
              <td>{{ h.reason }}</td>
              <td><Badge :tone="h.active ? 'danger' : 'neutral'">{{ h.active ? 'active' : 'released' }}</Badge></td>
              <td>{{ new Date(h.created_at).toLocaleString() }}</td>
              <td>
                <Button v-if="h.active" variant="secondary" :disabled="releaseHalt.isPending.value"
                  @click="releaseHalt.mutate(h.id)">Release</Button>
              </td>
            </tr>
          </tbody>
        </table>
        <div class="mt-4 grid gap-3 md:grid-cols-3">
          <div>
            <label for="ops-halt-scope" class="block text-sm font-medium">Halt scope</label>
            <select id="ops-halt-scope" v-model="haltForm.scope" class="mt-1 w-full rounded-lg border px-3 py-2">
              <option value="project">Project</option>
              <option value="wallet">Wallet</option>
              <option value="organization">Organization (operator)</option>
              <option value="network">Network (operator)</option>
              <option value="platform">Platform (operator)</option>
            </select>
          </div>
          <Input id="ops-halt-scope-id" v-model="haltForm.scope_id"
            label="Scope ID (wallet ID or network slug; blank for project)" />
          <Input id="ops-halt-reason" v-model="haltForm.reason" label="Reason (required)" />
        </div>
        <Button class="mt-3" variant="danger" :disabled="createHalt.isPending.value" @click="createHalt.mutate()">
          Raise halt
        </Button>
        <div class="mt-3 max-w-md">
          <Input id="ops-release-reason" v-model="releaseReason" label="Release reason (required to release)" />
        </div>
      </Card>

      <Card title="Treasury batches">
        <EmptyState v-if="!(batches.data.value ?? []).length" title="No batches"
          description="Batches group approved withdrawals; each member keeps its own intent and approvals." />
        <table v-else class="w-full text-sm">
          <thead><tr class="text-left text-ink-muted">
            <th scope="col" class="py-1">Label</th><th scope="col">Status</th>
            <th scope="col">Members</th><th scope="col">Action</th>
          </tr></thead>
          <tbody>
            <tr v-for="b in batches.data.value ?? []" :key="b.id" class="border-t align-top">
              <td class="py-2">{{ b.label || '—' }}</td>
              <td><Badge :tone="b.status === 'approved' ? 'success' : 'warning'">{{ b.status }}</Badge></td>
              <td>
                <span v-for="m in b.members" :key="m.id" class="block font-mono text-xs">
                  {{ m.asset }} {{ m.amount }} → {{ m.destination_address }} ({{ m.status }})
                </span>
              </td>
              <td>
                <Button v-if="b.status === 'open'" :disabled="approveBatch.isPending.value"
                  @click="approveBatch.mutate(b.id)">Approve batch</Button>
              </td>
            </tr>
          </tbody>
        </table>
        <h3 class="mt-4 text-sm font-medium">New batch from approved withdrawals</h3>
        <EmptyState v-if="!approvedUnbatched.length" title="No approved unbatched withdrawals"
          description="Approved withdrawals not yet in a batch will be selectable here." />
        <div v-else class="mt-2 space-y-2">
          <label v-for="w in approvedUnbatched" :key="w.id" class="flex items-center gap-2 text-sm">
            <input v-model="batchMembers" type="checkbox" :value="w.id" />
            <span class="font-mono text-xs">{{ w.asset }} {{ w.amount }} → {{ w.destination_address }}</span>
          </label>
        </div>
        <div class="mt-3 max-w-md">
          <Input id="ops-batch-label" v-model="batchLabel" label="Batch label" />
        </div>
        <Button class="mt-3" :disabled="createBatch.isPending.value || !batchMembers.length"
          @click="createBatch.mutate()">Create batch</Button>
      </Card>

      <Card v-if="auth.isPlatformAdmin" title="Platform halt (operator kill switch)">
        <p class="text-sm">
          Status:
          <Badge :tone="platformHalt.data.value?.active ? 'danger' : 'success'">
            {{ platformHalt.data.value?.active ? 'active' : 'inactive' }}
          </Badge>
          <span v-if="platformHalt.data.value?.reason" class="text-ink-muted">
            — {{ platformHalt.data.value.reason }}
          </span>
        </p>
        <div class="mt-3 max-w-md">
          <Input id="ops-platform-halt-reason" v-model="platformHaltReason"
            label="Reason (required to activate)" />
        </div>
        <div class="mt-3 space-x-2">
          <Button variant="danger" :disabled="setPlatformHalt.isPending.value"
            @click="setPlatformHalt.mutate(true)">Activate platform halt</Button>
          <Button variant="secondary" :disabled="setPlatformHalt.isPending.value"
            @click="setPlatformHalt.mutate(false)">Deactivate</Button>
        </div>
      </Card>

      <Card title="Finance export">
        <p class="text-sm text-ink-muted">
          Ledger journal for this project as CSV (integer base units).
        </p>
        <Button class="mt-3" variant="secondary" :disabled="exportJournal.isPending.value"
          @click="exportJournal.mutate()">Download journal CSV</Button>
      </Card>

      <Card title="Wallet reconciliation">
        <div class="grid gap-3 md:grid-cols-2">
          <div>
            <label for="ops-recon-wallet" class="block text-sm font-medium">Wallet</label>
            <select id="ops-recon-wallet" v-model="recon.wallet_id" class="mt-1 w-full rounded-lg border px-3 py-2">
              <option value="">Wallet…</option>
              <option v-for="w in wallets.data.value ?? []" :key="w.id" :value="w.id">{{ w.label }}</option>
            </select>
          </div>
          <div>
            <label for="ops-recon-network" class="block text-sm font-medium">Network</label>
            <select id="ops-recon-network" v-model="recon.network" class="mt-1 w-full rounded-lg border px-3 py-2">
              <option value="">Network…</option>
              <option v-for="n in networks.data.value ?? []" :key="n.slug" :value="n.slug">{{ n.name }}</option>
            </select>
          </div>
        </div>
        <Button class="mt-3" variant="secondary" :disabled="runRecon.isPending.value" @click="runRecon.mutate()">
          Run reconciliation
        </Button>
        <table v-if="reconResult" class="mt-3 w-full text-sm">
          <thead><tr class="text-left text-ink-muted">
            <th scope="col" class="py-1">Asset</th><th scope="col">Deposits</th>
            <th scope="col">Settled out</th><th scope="col">Expected</th>
            <th scope="col">Ledger claim</th><th scope="col">Difference</th>
          </tr></thead>
          <tbody>
            <tr v-for="row in reconResult.assets" :key="row.asset" class="border-t font-mono text-xs">
              <td class="py-2">{{ row.asset }}</td>
              <td>{{ row.observed_deposits }}</td>
              <td>{{ row.settled_withdrawals }}</td>
              <td>{{ row.expected_wallet_custody ?? row.expected_custody }}</td>
              <td>{{ row.ledger_customer_claim ?? row.ledger_custody }}</td>
              <td>
                <Badge :tone="row.balanced ? 'success' : 'danger'">{{ row.difference }}</Badge>
              </td>
            </tr>
          </tbody>
        </table>
      </Card>
    </template>
  </div>
</template>

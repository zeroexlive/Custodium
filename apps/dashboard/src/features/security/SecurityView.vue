<script setup lang="ts">
import { computed, ref } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import { api } from '@/api/client'
import type { TotpSetup } from '@/api/types'
import Button from '@/components/ui/Button.vue'
import Card from '@/components/ui/Card.vue'
import Badge from '@/components/ui/Badge.vue'
import Input from '@/components/ui/Input.vue'

const client = useQueryClient()
const me = useQuery({ queryKey: ['me'], queryFn: api.me })
const enabled = computed(() => me.data.value?.totp_enabled === true)

const setupData = ref<TotpSetup | null>(null)
const code = ref('')
const disableCode = ref('')
const recoveryCodes = ref<string[]>([])
const error = ref('')
const notice = ref('')

const setup = useMutation({
  mutationFn: () => api.totpSetup(),
  onSuccess: (data) => { setupData.value = data; error.value = ''; notice.value = '' },
  onError: (e) => { error.value = e instanceof Error ? e.message : 'Setup failed' },
})
const enable = useMutation({
  mutationFn: () => api.totpEnable(code.value.trim()),
  onSuccess: (data) => {
    recoveryCodes.value = data.recovery_codes
    setupData.value = null; code.value = ''
    notice.value = 'Two-factor authentication is on. Store the recovery codes below somewhere safe — they are shown only once.'
    void client.invalidateQueries({ queryKey: ['me'] })
  },
  onError: (e) => { error.value = e instanceof Error ? e.message : 'Enable failed' },
})
const currentPassword = ref('')
const newPassword = ref('')
const changePassword = useMutation({
  mutationFn: () => api.changePassword(currentPassword.value, newPassword.value),
  onSuccess: () => {
    currentPassword.value = ''; newPassword.value = ''
    notice.value = 'Password updated. Other sessions were signed out.'
    error.value = ''
  },
  onError: (e) => { error.value = e instanceof Error ? e.message : 'Password change failed' },
})

const stepUpPassword = ref('')
const stepUpCode = ref('')
const stepUp = useMutation({
  mutationFn: () => api.stepUp(stepUpPassword.value, stepUpCode.value.trim() || undefined),
  onSuccess: () => {
    stepUpPassword.value = ''; stepUpCode.value = ''
    notice.value = 'Step-up authentication complete for the next 10 minutes.'
    error.value = ''
  },
  onError: (e) => { error.value = e instanceof Error ? e.message : 'Step-up failed' },
})

const sessions = useQuery({ queryKey: ['sessions'], queryFn: api.listSessions })
const revokeSession = useMutation({
  mutationFn: (id: string) => api.revokeSession(id),
  onSuccess: () => { void client.invalidateQueries({ queryKey: ['sessions'] }) },
  onError: (e) => { error.value = e instanceof Error ? e.message : 'Revoke failed' },
})

const disable = useMutation({
  mutationFn: () => api.totpDisable(disableCode.value.trim()),
  onSuccess: () => {
    disableCode.value = ''; recoveryCodes.value = []
    notice.value = 'Two-factor authentication is off.'
    void client.invalidateQueries({ queryKey: ['me'] })
  },
  onError: (e) => { error.value = e instanceof Error ? e.message : 'Disable failed' },
})
</script>

<template>
  <div class="space-y-6">
    <div>
      <h1 class="text-2xl font-semibold">Security</h1>
      <p class="text-sm text-ink-muted">
        Password, two-factor authentication (TOTP), step-up authentication,
        and active sessions for your dashboard account.
      </p>
    </div>

    <p v-if="error" role="alert" class="text-sm text-danger">{{ error }}</p>
    <p v-if="notice" class="text-sm text-success">{{ notice }}</p>

    <Card v-if="me.data.value?.mfa_enrollment_required" title="Two-factor authentication required">
      <p class="text-sm text-danger">
        Administrator accounts must enable two-factor authentication before
        using the rest of the dashboard. Set it up below.
      </p>
    </Card>

    <Card title="Change password">
      <form class="grid gap-4 md:grid-cols-3" @submit.prevent="changePassword.mutate()">
        <Input id="current-password" v-model="currentPassword" label="Current password" type="password" required autocomplete="current-password" />
        <Input id="new-password" v-model="newPassword" label="New password" type="password" required autocomplete="new-password" />
        <div class="flex items-end">
          <Button type="submit" :disabled="changePassword.isPending.value">Change password</Button>
        </div>
      </form>
    </Card>

    <Card title="Step-up authentication">
      <p class="text-sm text-ink-muted">
        Sensitive administrator actions (disabling or enabling accounts)
        require a recent step-up: your password, plus a two-factor code
        when enabled.
      </p>
      <form class="mt-4 grid gap-4 md:grid-cols-3" @submit.prevent="stepUp.mutate()">
        <Input id="stepup-password" v-model="stepUpPassword" label="Password" type="password" required autocomplete="current-password" />
        <Input id="stepup-code" v-model="stepUpCode" label="Two-factor code (if enabled)" autocomplete="one-time-code" />
        <div class="flex items-end">
          <Button type="submit" :disabled="stepUp.isPending.value">Confirm step-up</Button>
        </div>
      </form>
    </Card>

    <Card title="Active sessions">
      <p v-if="sessions.isPending.value">Loading…</p>
      <p v-else-if="sessions.isError.value" role="alert" class="text-danger">Could not load sessions.</p>
      <div v-else class="overflow-x-auto">
        <table class="w-full text-sm">
          <thead><tr class="text-left border-b">
            <th scope="col" class="py-2 pr-3">Created</th><th scope="col" class="py-2 pr-3">Last used</th>
            <th scope="col" class="py-2 pr-3">Expires</th><th scope="col" class="py-2">Action</th>
          </tr></thead>
          <tbody>
            <tr v-for="session in sessions.data.value" :key="session.id" class="border-b align-top">
              <td class="py-2 pr-3 font-mono text-xs">{{ session.created_at }}</td>
              <td class="py-2 pr-3 font-mono text-xs">{{ session.last_used_at ?? '—' }}</td>
              <td class="py-2 pr-3 font-mono text-xs">{{ session.expires_at }}</td>
              <td class="py-2">
                <Badge v-if="session.current" tone="success">This session</Badge>
                <Button v-else variant="secondary" @click="revokeSession.mutate(session.id)">Revoke</Button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </Card>

    <Card title="Two-factor authentication">
      <div class="flex items-center gap-3">
        <span class="text-sm">Status:</span>
        <Badge :tone="enabled ? 'success' : 'neutral'">{{ enabled ? 'Enabled' : 'Not enabled' }}</Badge>
      </div>

      <div v-if="!enabled" class="mt-4 space-y-4">
        <Button v-if="!setupData" :disabled="setup.isPending.value" @click="setup.mutate()">Set up two-factor authentication</Button>
        <div v-else class="space-y-3">
          <p class="text-sm">
            Add this secret to your authenticator app (or open the provisioning URI on the
            device), then enter the 6-digit code it shows to finish enabling.
          </p>
          <p class="text-sm"><span class="text-ink-muted">Secret:</span> <code class="break-all">{{ setupData.secret }}</code></p>
          <p class="text-sm"><span class="text-ink-muted">Provisioning URI:</span> <code class="break-all">{{ setupData.provisioning_uri }}</code></p>
          <form class="flex flex-wrap items-end gap-3" @submit.prevent="enable.mutate()">
            <Input id="totp-enable-code" v-model="code" label="Authenticator code" required autocomplete="one-time-code" />
            <Button type="submit" :disabled="enable.isPending.value">Enable</Button>
          </form>
        </div>
      </div>

      <div v-else class="mt-4 space-y-3">
        <form class="flex flex-wrap items-end gap-3" @submit.prevent="disable.mutate()">
          <Input id="totp-disable-code" v-model="disableCode" label="Current code or a recovery code" required autocomplete="one-time-code" />
          <Button type="submit" variant="danger" :disabled="disable.isPending.value">Disable two-factor authentication</Button>
        </form>
      </div>

      <div v-if="recoveryCodes.length" class="mt-4 space-y-2">
        <p class="text-sm font-medium">Recovery codes — shown once, store them now:</p>
        <ul class="grid grid-cols-2 gap-1 font-mono text-sm md:grid-cols-4">
          <li v-for="rc in recoveryCodes" :key="rc">{{ rc }}</li>
        </ul>
      </div>
    </Card>
  </div>
</template>

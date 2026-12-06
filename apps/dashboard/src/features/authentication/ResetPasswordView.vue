<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '@/api/client'
import Button from '@/components/ui/Button.vue'
import Input from '@/components/ui/Input.vue'
import Card from '@/components/ui/Card.vue'

const route = useRoute(); const router = useRouter()
const token = ref(typeof route.query.token === 'string' ? route.query.token : '')
const email = ref(''); const newPassword = ref('')
const error = ref<string | null>(null); const notice = ref<string | null>(null)
const busy = ref(false)

async function requestReset(): Promise<void> {
  error.value = null; busy.value = true
  try {
    const result = await api.requestPasswordReset(email.value.trim())
    notice.value = result.detail
  } catch (e) { error.value = e instanceof Error ? e.message : 'Request failed' }
  finally { busy.value = false }
}

async function confirmReset(): Promise<void> {
  error.value = null; busy.value = true
  try {
    await api.confirmPasswordReset(token.value.trim(), newPassword.value)
    await router.push({ name: 'login' })
  } catch (e) { error.value = e instanceof Error ? e.message : 'Reset failed' }
  finally { busy.value = false }
}
</script>
<template>
  <main class="min-h-screen flex items-center justify-center p-4">
    <Card title="Reset your password" class="w-full max-w-md">
      <form v-if="!token" class="space-y-4" @submit.prevent="requestReset">
        <p class="text-sm text-ink-muted">
          Enter your account email and we will send a single-use reset link
          if an account exists for it.
        </p>
        <Input id="reset-email" v-model="email" label="Email" type="email" required autocomplete="email" />
        <p v-if="notice" role="status" class="text-sm text-success">{{ notice }}</p>
        <p v-if="error" role="alert" class="text-sm text-danger">{{ error }}</p>
        <Button type="submit" :disabled="busy">Send reset link</Button>
      </form>
      <form v-else class="space-y-4" @submit.prevent="confirmReset">
        <p class="text-sm text-ink-muted">Choose a new password for your account.</p>
        <Input id="reset-new-password" v-model="newPassword" label="New password" type="password" required autocomplete="new-password" />
        <p v-if="error" role="alert" class="text-sm text-danger">{{ error }}</p>
        <Button type="submit" :disabled="busy">Set new password</Button>
      </form>
      <p class="mt-4 text-sm"><RouterLink class="underline" :to="{ name: 'login' }">Back to sign in</RouterLink></p>
    </Card>
  </main>
</template>

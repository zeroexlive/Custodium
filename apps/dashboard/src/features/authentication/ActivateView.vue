<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '@/api/client'
import Button from '@/components/ui/Button.vue'
import Input from '@/components/ui/Input.vue'
import Card from '@/components/ui/Card.vue'

const route = useRoute(); const router = useRouter()
const token = ref(typeof route.query.token === 'string' ? route.query.token : '')
const newPassword = ref('')
const error = ref<string | null>(null); const busy = ref(false)

async function activate(): Promise<void> {
  error.value = null; busy.value = true
  try {
    await api.activateAccount(token.value.trim(), newPassword.value)
    await router.push({ name: 'login' })
  } catch (e) { error.value = e instanceof Error ? e.message : 'Activation failed' }
  finally { busy.value = false }
}
</script>
<template>
  <main class="min-h-screen flex items-center justify-center p-4">
    <Card title="Activate your account" class="w-full max-w-md">
      <form class="space-y-4" @submit.prevent="activate">
        <p class="text-sm text-ink-muted">
          Your account was created by the Custodium platform team. Set your
          own password to activate it, then sign in and enable two-factor
          authentication.
        </p>
        <Input v-if="!token" id="activation-token" v-model="token" label="Activation token" required autocomplete="one-time-code" />
        <Input id="activation-password" v-model="newPassword" label="Password" type="password" required autocomplete="new-password" />
        <p v-if="error" role="alert" class="text-sm text-danger">{{ error }}</p>
        <Button type="submit" :disabled="busy">Activate account</Button>
      </form>
      <p class="mt-4 text-sm"><RouterLink class="underline" :to="{ name: 'login' }">Back to sign in</RouterLink></p>
    </Card>
  </main>
</template>

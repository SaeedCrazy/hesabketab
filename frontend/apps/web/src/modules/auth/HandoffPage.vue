<script setup lang="ts">
import { useApi, useSession } from '@hk/auth'
import { HkButton, HkLoadingState } from '@hk/ui'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useFormat } from '../../composables/format.ts'
import AuthFrame from './AuthFrame.vue'
import { handoffWaits, holdHandoff, releaseHandoff, takeFragment } from './handoff.ts'
import { useSignOut } from './sign-out.ts'

/**
 * ورود از کسب‌وکار دیگر. توکن یک بار و تا ۶۰ ثانیه کار می‌کند، پس همان لحظه مصرف می‌شود؛ ولی برنامه تا کاربر نام حساب را نبیند و
 * تأیید نکند باز نمی‌شود، چون مرورگری که کسی در آن وارد نبوده نمی‌داند این پیوند از کیست.
 */
const { t } = useI18n()
const { digits } = useFormat()
const api = useApi()
const session = useSession()
const router = useRouter()
const signOut = useSignOut()

const busy = ref(true)
const problem = ref<unknown>(null)
const token = takeFragment()

async function claim(): Promise<void> {
  busy.value = true
  problem.value = null
  try {
    if (token !== '') {
      const waited = handoffWaits()
      holdHandoff()
      try {
        await api.POST('/api/v1/auth/session-handoff', { body: { handoff_token: token } })
      } catch (error) {
        if (!waited) releaseHandoff()
        throw error
      }
      holdHandoff() // زبانهٔ دیگری که هنوز نشستی نمی‌دید شاید نشانه را برداشته باشد
    }
    await session.load()
    if (!session.isSignedIn) {
      releaseHandoff()
      await router.replace('/login')
    } else if (!handoffWaits()) await router.replace('/')
  } catch (error) {
    problem.value = error
  } finally {
    busy.value = false
  }
}
if (token === '' && !handoffWaits()) void router.replace('/')
else void claim()

async function proceed(): Promise<void> {
  releaseHandoff()
  await router.replace('/')
}
async function leave(): Promise<void> {
  if (await signOut()) releaseHandoff() // خروجی که نشد هنوز همان حساب ناشناس است
}
</script>

<template>
  <AuthFrame :title="t('auth.handoff.title')">
    <ProblemNotice
      v-if="problem"
      :problem="problem"
      :retry="t('auth.reset.toLogin')"
      @retry="router.replace('/login')"
    />
    <HkLoadingState v-else-if="busy" :label="t('common.loading')" />
    <div v-else-if="session.me" class="flex flex-col gap-5">
      <dl class="card flex flex-col gap-3 p-5 text-sm">
        <div>
          <dt class="text-xs text-muted">{{ t('auth.handoff.account') }}</dt>
          <dd class="font-bold text-strong" dir="auto">{{ session.me.display_name }}</dd>
          <dd v-if="session.me.phone" class="text-start text-secondary">
            <bdi dir="ltr" class="num">{{ digits(session.me.phone) }}</bdi>
          </dd>
        </div>
        <div v-if="session.tenant">
          <dt class="text-xs text-muted">{{ t('auth.handoff.business') }}</dt>
          <dd class="font-bold text-strong" dir="auto">{{ session.tenant.display_name }}</dd>
        </div>
      </dl>
      <p class="text-sm leading-7 text-secondary">{{ t('auth.handoff.text') }}</p>
      <HkButton size="lg" @click="proceed">{{ t('auth.handoff.continue') }}</HkButton>
      <HkButton variant="ghost" @click="leave">{{ t('auth.handoff.notMe') }}</HkButton>
    </div>
  </AuthFrame>
</template>

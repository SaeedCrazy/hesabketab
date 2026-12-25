<script setup lang="ts">
import { useAuthGate, useSession } from '@hk/auth'
import { HkAlert, HkButton, HkModal } from '@hk/ui'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import ProblemNotice from '../../components/ProblemNotice.vue'
import FactorForm from './FactorForm.vue'
import LoginFlow from './LoginFlow.vue'

/**
 * پنجره‌های دروازهٔ ورود روی همان صفحه، تا فرم نیمه‌کاره سر جایش بماند: نشستی که تمام شده (بستنی نیست) و کار حساسی که تأیید
 * تازه می‌خواهد (بستنی است و کار انجام نمی‌شود). آدم دیگری که وارد شود صفحهٔ آدم پیشین را نمی‌بیند.
 */
const { t } = useI18n()
const gate = useAuthGate()
const session = useSession()
const route = useRoute()
const router = useRouter()
const problem = ref<unknown>(null)

const signIn = computed(() => gate.challenge.value === 'sign-in')
const stepUp = computed({
  get: () => gate.challenge.value === 'step-up',
  set: (open) => {
    if (!open) gate.settle(false)
  },
})
const methods = computed(() => session.me?.session?.mfa_methods ?? [])
const halfway = ref(false)

watch(gate.challenge, (challenge) => {
  problem.value = null
  halfway.value = false
  if (challenge === 'step-up') session.load().catch((error: unknown) => (problem.value = error))
  if (challenge === 'second-factor') void complete()
})

/** کسب‌وکار همین حالا عامل دوم را لازم کرده است: کاربر به صفحهٔ آن می‌رود و درخواست کنار گذاشته می‌شود. */
async function complete(): Promise<void> {
  gate.settle(false)
  await session.load().catch(() => undefined)
  if (session.status === 'second-factor') await router.push({ name: 'second-factor', query: { next: route.fullPath } })
}

async function signedIn(): Promise<void> {
  problem.value = null
  try {
    if (!(await session.resume())) return location.assign('/')
    if (session.status === 'second-factor' && methods.value.length > 0) halfway.value = true
    else if (session.status === 'second-factor') location.assign('/second-factor')
    else if (session.status === 'anonymous') problem.value = new Error('no session cookie')
    else gate.settle(true)
  } catch (error) {
    problem.value = error
  }
}

async function confirmed(): Promise<void> {
  await session.load().catch(() => undefined) // زمان عامل دوم تازه شد؛ نرسیدنش کار را متوقف نمی‌کند
  gate.settle(true)
}

function leave(): void {
  gate.settle(false)
  location.assign('/login')
}
</script>

<template>
  <HkModal :open="signIn" :title="t('auth.expired.title')" :description="t('auth.expired.text')" size="sm" persistent>
    <FactorForm v-if="halfway" :methods="methods" @done="signedIn" />
    <LoginFlow v-else :login="session.me?.phone ?? ''" @done="signedIn" />
    <ProblemNotice v-if="problem" class="mt-4" :problem="problem" />
    <template #footer>
      <HkButton variant="ghost" @click="leave">{{ t('auth.expired.leave') }}</HkButton>
    </template>
  </HkModal>

  <HkModal v-model:open="stepUp" :title="t('auth.stepUp.title')" :description="t('auth.stepUp.text')" size="sm">
    <ProblemNotice v-if="problem" :problem="problem" />
    <FactorForm v-else-if="methods.length > 0" :methods="methods" @done="confirmed" />
    <HkAlert v-else tone="warning">{{ t('auth.stepUp.noWay') }}</HkAlert>
  </HkModal>
</template>

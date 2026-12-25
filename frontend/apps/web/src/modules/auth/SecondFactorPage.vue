<script setup lang="ts">
import { useSession } from '@hk/auth'
import { HkButton } from '@hk/ui'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { safeNext } from '../../router/guard.ts'
import AuthFrame from './AuthFrame.vue'
import FactorForm from './FactorForm.vue'
import TotpEnroll from './TotpEnroll.vue'
import { useSignOut } from './sign-out.ts'

/** ورودی که کسب‌وکار برایش عامل دوم خواسته است. حسابی که هیچ راه تأییدی ندارد همین‌جا برنامهٔ رمزساز را روشن می‌کند. */
const { t } = useI18n()
const session = useSession()
const route = useRoute()
const router = useRouter()
const signOut = useSignOut()
const problem = ref<unknown>(null)
const methods = session.me?.session?.mfa_methods ?? []

async function enter(): Promise<void> {
  problem.value = null
  try {
    await session.load()
    await router.replace(safeNext(route.query.next))
  } catch (error) {
    problem.value = error
  }
}
if (session.status !== 'second-factor') void enter()
</script>

<template>
  <AuthFrame
    :title="methods.length > 0 ? t('auth.factor.title') : t('auth.totp.title')"
    :text="methods.length > 0 ? t('auth.factor.required') : t('auth.totp.required')"
  >
    <FactorForm v-if="methods.length > 0" :methods="methods" @done="enter" />
    <TotpEnroll v-else @done="enter" />
    <ProblemNotice v-if="problem" :problem="problem" :retry="t('common.actions.retry')" @retry="enter" />
    <HkButton variant="ghost" @click="signOut()">{{ t('shell.user.logout') }}</HkButton>
  </AuthFrame>
</template>

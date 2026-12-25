<script setup lang="ts">
import { useSession } from '@hk/auth'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { safeNext } from '../../router/guard.ts'
import { releaseHandoff } from './handoff.ts'
import AuthFrame from './AuthFrame.vue'
import LoginFlow from './LoginFlow.vue'

const { t } = useI18n()
const session = useSession()
const route = useRoute()
const router = useRouter()
const problem = ref<unknown>(null)

/** کوکی نشست تازه است؛ وضعیت را از خود سرور می‌خواند و نگهبان بقیهٔ راه را نشان می‌دهد. */
async function enter(): Promise<void> {
  problem.value = null
  releaseHandoff() // همین حالا با رمز یا کد خودش وارد شد
  try {
    await session.load()
    await router.replace(safeNext(route.query.next))
  } catch (error) {
    problem.value = error
  }
}
</script>

<template>
  <AuthFrame :title="t('auth.login.title')" :text="t('auth.login.subtitle')">
    <LoginFlow @done="enter">
      <RouterLink to="/forgot-password" class="self-start py-2 text-sm text-brand underline underline-offset-4">
        {{ t('auth.login.forgot') }}
      </RouterLink>
    </LoginFlow>
    <ProblemNotice v-if="problem" :problem="problem" :retry="t('common.actions.retry')" @retry="enter" />
  </AuthFrame>
</template>

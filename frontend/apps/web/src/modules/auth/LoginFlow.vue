<script setup lang="ts">
import type { components } from '@hk/api-client'
import { useApi } from '@hk/auth'
import { HkAlert, HkButton, HkFormField, HkInput, HkSegmented } from '@hk/ui'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import PasswordInput from '../../components/PasswordInput.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useStepFocus } from '../../composables/step-focus.ts'
import { useSubmit } from '../../composables/submit.ts'
import CodeInput from './CodeInput.vue'
import NextStep from './NextStep.vue'
import ResendCode from './ResendCode.vue'
import { useSmsCode } from './sms-code.ts'

type LoginResult = components['schemas']['LoginResult']

/**
 * همهٔ راه ورود، از رمز یا کد پیامکی تا عامل دوم و رمز تازه. صفحهٔ ورود و پنجرهٔ «نشست تمام شد» همین را نشان می‌دهند. خطای ورود
 * نمی‌گوید کدام بخش نادرست بود.
 */
const props = defineProps<{ login?: string }>()
const emit = defineEmits<{ done: [] }>()

const { t } = useI18n()
const api = useApi()
const sms = useSmsCode()

const way = ref<'password' | 'code'>('password')
const ways = computed(() => [
  { value: 'password' as const, label: t('auth.login.byPassword') },
  { value: 'code' as const, label: t('auth.login.byCode') },
])
const name = ref(props.login ?? '')
const secret = ref('')
const code = ref('')
const changed = ref(false)
const tried = ref(false)
/** ورودی که سرور هنوز نشستش را باز نکرده است */
const next = ref<LoginResult | null>(null)

const missing = (value: string): string | null => (tried.value && value.trim() === '' ? t('common.required') : null)

function proceed(result: LoginResult): void {
  tried.value = false
  secret.value = ''
  code.value = ''
  if (result.status === 'ok') return emit('done')
  next.value = result
}

const byPassword = useSubmit(
  async () => (await api.POST('/api/v1/auth/login', { body: { login: name.value, password: secret.value } })).data,
  proceed,
)
const byCode = useSubmit(
  async (_key: string, challenge: string) =>
    (await api.POST('/api/v1/auth/otp/verify', { body: { challenge, code: code.value } })).data,
  proceed,
)

function start(): void {
  tried.value = true
  changed.value = false
  if (name.value.trim() === '') return
  if (way.value === 'code') {
    tried.value = false // گام کد فرم دیگری است و هنوز کسی چیزی در آن ننوشته
    void sms.request.submit({ purpose: 'login', phone: name.value })
  } else if (secret.value !== '') void byPassword.submit()
}
function enterCode(): void {
  tried.value = true
  if (code.value !== '' && sms.challenge.value !== null) void byCode.submit(sms.challenge.value)
}
function restart(): void {
  next.value = null
  tried.value = false
  sms.reset()
  byCode.reset()
  byPassword.reset()
}
function passwordChanged(): void {
  restart()
  changed.value = true
}
const problem = computed(() => {
  if (sms.sent.value) return byCode.problem.value ?? sms.request.problem.value
  return way.value === 'code' ? sms.request.problem.value : byPassword.problem.value
})
const root = ref<HTMLElement | null>(null)
useStepFocus(root, () => next.value?.status ?? sms.sent.value)
</script>

<template>
  <div ref="root" class="flex flex-col gap-6">
    <HkAlert v-if="changed" tone="success">{{ t('auth.login.passwordChanged') }}</HkAlert>

    <NextStep v-if="next" :result="next" @done="proceed" @changed="passwordChanged" @back="restart" />

    <form v-else-if="sms.sent.value" class="flex flex-col gap-5" novalidate @submit.prevent="enterCode">
      <HkFormField :label="t('auth.code.label')" :hint="t('auth.code.hint')" :error="missing(code)" required>
        <CodeInput v-model="code" />
      </HkFormField>
      <ProblemNotice v-if="problem" :problem="problem" />
      <HkButton type="submit" size="lg" :loading="byCode.pending.value">{{ t('auth.login.submit') }}</HkButton>
      <ResendCode
        :wait="sms.wait.value"
        :loading="sms.request.pending.value"
        @send="sms.request.submit({ purpose: 'login', phone: name })"
      />
      <HkButton variant="ghost" @click="restart">{{ t('auth.login.back') }}</HkButton>
    </form>

    <form v-else class="flex flex-col gap-5" novalidate @submit.prevent="start">
      <HkSegmented v-model="way" :options="ways" :label="t('auth.login.way')" class="self-start" />
      <HkFormField
        :label="way === 'code' ? t('auth.login.mobile') : t('auth.login.name')"
        :error="missing(name)"
        required
      >
        <HkInput
          v-model="name"
          size="lg"
          dir="ltr"
          name="username"
          :inputmode="way === 'code' ? 'tel' : 'text'"
          autocomplete="username"
          autocapitalize="off"
          spellcheck="false"
        />
      </HkFormField>
      <HkFormField v-if="way === 'password'" :label="t('auth.login.password')" :error="missing(secret)" required>
        <PasswordInput v-model="secret" name="password" autocomplete="current-password" />
      </HkFormField>
      <ProblemNotice v-if="problem" :problem="problem" />
      <HkButton type="submit" size="lg" :loading="byPassword.pending.value || sms.request.pending.value">
        {{ way === 'code' ? t('auth.code.send') : t('auth.login.submit') }}
      </HkButton>
      <slot />
    </form>
  </div>
</template>

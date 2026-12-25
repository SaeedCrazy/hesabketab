<script setup lang="ts">
import type { components } from '@hk/api-client'
import { useApi, useSession } from '@hk/auth'
import { HkAlert, HkButton, HkFormField } from '@hk/ui'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import PasswordInput from '../../components/PasswordInput.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useSubmit } from '../../composables/submit.ts'
import CodeInput from './CodeInput.vue'
import QrCode from './QrCode.vue'
import RecoveryCodes from './RecoveryCodes.vue'

/** روشن کردن برنامهٔ رمزساز: رمز (اگر حساب رمز دارد)، اسکن کد، کد نخست و در پایان کدهای بازیابی که فقط یک بار دیده می‌شود. */
const emit = defineEmits<{ done: [] }>()

const { t } = useI18n()
const api = useApi()
const session = useSession()

const password = ref('')
const code = ref('')
const tried = ref(false)
const enrollment = ref<components['schemas']['TotpEnrollment'] | null>(null)
const recovery = ref<readonly string[] | null>(null)
/** کلید چهارتایی خواناتر است؛ برنامه‌های رمزساز فاصله را نادیده می‌گیرند */
const secret = computed(() => enrollment.value?.secret.replace(/(.{4})(?=.)/gu, '$1 ') ?? '')

const enroll = useSubmit(
  async () =>
    (
      await api.POST('/api/v1/auth/totp', {
        body: session.me?.has_password === true ? { password: password.value } : {},
      })
    ).data,
  (value) => {
    tried.value = false
    password.value = ''
    enrollment.value = value
  },
)
const confirm = useSubmit(
  async () => (await api.POST('/api/v1/auth/totp/confirm', { body: { code: code.value } })).data,
  (value) => {
    enrollment.value = null
    recovery.value = value.recovery_codes
  },
)

function begin(): void {
  tried.value = true
  if (session.me?.has_password !== true || password.value !== '') void enroll.submit()
}
function check(): void {
  tried.value = true
  if (code.value !== '') void confirm.submit()
}
</script>

<template>
  <RecoveryCodes v-if="recovery" :codes="recovery" @done="emit('done')" />

  <form v-else-if="enrollment" class="flex flex-col gap-5" novalidate @submit.prevent="check">
    <ol class="flex list-decimal flex-col gap-3 ps-5 text-sm leading-7 text-default">
      <li>{{ t('auth.totp.install') }}</li>
      <li>{{ t('auth.totp.scan') }}</li>
      <li>{{ t('auth.totp.type') }}</li>
    </ol>
    <QrCode :text="enrollment.uri" :label="t('auth.totp.qr')" />
    <div class="flex flex-col gap-1">
      <a :href="enrollment.uri" class="py-2 text-sm text-brand underline underline-offset-4">
        {{ t('auth.totp.openApp') }}
      </a>
      <p class="text-xs text-muted">{{ t('auth.totp.manual') }}</p>
      <code dir="ltr" class="rounded-lg bg-sunken px-3 py-2 text-start text-sm break-all text-strong select-all">{{
        secret
      }}</code>
    </div>
    <HkFormField
      :label="t('auth.factor.totp')"
      :hint="t('auth.factor.totpHint')"
      :error="tried && code === '' ? t('common.required') : null"
      required
    >
      <CodeInput v-model="code" />
    </HkFormField>
    <ProblemNotice v-if="confirm.problem.value" :problem="confirm.problem.value" />
    <HkButton type="submit" size="lg" :loading="confirm.pending.value">{{ t('auth.totp.confirm') }}</HkButton>
  </form>

  <form v-else class="flex flex-col gap-5" novalidate @submit.prevent="begin">
    <HkAlert :live="false">{{ t('auth.totp.what') }}</HkAlert>
    <HkFormField
      v-if="session.me?.has_password"
      :label="t('auth.password.current')"
      :hint="t('auth.totp.passwordHint')"
      :error="tried && password === '' ? t('common.required') : null"
      required
    >
      <PasswordInput v-model="password" autocomplete="current-password" />
    </HkFormField>
    <ProblemNotice v-if="enroll.problem.value" :problem="enroll.problem.value" />
    <HkButton type="submit" size="lg" :loading="enroll.pending.value">{{ t('auth.totp.start') }}</HkButton>
  </form>
</template>

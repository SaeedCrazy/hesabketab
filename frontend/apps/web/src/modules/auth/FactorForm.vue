<script setup lang="ts">
import type { components } from '@hk/api-client'
import { useApi, type SecondFactor } from '@hk/auth'
import { HkButton, HkFormField } from '@hk/ui'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import PasswordInput from '../../components/PasswordInput.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useStepFocus } from '../../composables/step-focus.ts'
import { useSubmit } from '../../composables/submit.ts'
import CodeInput from './CodeInput.vue'
import ResendCode from './ResendCode.vue'
import { useSmsCode } from './sms-code.ts'

type LoginResult = components['schemas']['LoginResult']

/** تأیید با یکی از راه‌هایی که سرور گفته است. بلیت فقط در میانهٔ ورود هست؛ بی آن نشست باز تأیید می‌شود. */
const props = defineProps<{ methods: readonly SecondFactor[]; ticket?: string }>()
const emit = defineEmits<{ done: [result: LoginResult] }>()

const ORDER: readonly SecondFactor[] = ['totp', 'otp_sms', 'password', 'recovery']

const { t } = useI18n()
const api = useApi()
const sms = useSmsCode()
const options = computed(() => ORDER.filter((method) => props.methods.includes(method)))
const chosen = ref<SecondFactor>()
const method = computed(() => chosen.value ?? options.value[0] ?? 'recovery')
const code = ref('')
const missing = ref(false)

const { submit, pending, problem, clear } = useSubmit(
  async () => {
    const { data } = await api.POST('/api/v1/auth/mfa/verify', {
      body: {
        method: method.value,
        code: code.value,
        ...(props.ticket === undefined ? {} : { mfa_token: props.ticket }),
        ...(method.value === 'otp_sms' ? { challenge: sms.challenge.value } : {}),
      },
    })
    return data
  },
  (result) => {
    code.value = ''
    emit('done', result)
  },
)

watch(method, () => {
  code.value = ''
  missing.value = false
  clear()
})

const root = ref<HTMLElement | null>(null)
useStepFocus(root, () => [method.value, sms.sent.value].join())

function sendCode(): void {
  void sms.request.submit({ purpose: 'mfa', ...(props.ticket === undefined ? {} : { token: props.ticket }) })
}

function verify(): void {
  missing.value = code.value.trim() === ''
  if (!missing.value) void submit()
}
</script>

<template>
  <form ref="root" class="flex flex-col gap-5" novalidate @submit.prevent="verify">
    <template v-if="method === 'otp_sms' && !sms.sent.value">
      <p class="text-sm leading-7 text-default">{{ t('auth.factor.smsText') }}</p>
      <HkButton size="lg" :loading="sms.request.pending.value" @click="sendCode">{{ t('auth.code.send') }}</HkButton>
    </template>
    <template v-else>
      <HkFormField
        :key="method"
        :label="t(`auth.factor.${method}`)"
        :hint="t(`auth.factor.${method}Hint`)"
        :error="missing ? t('common.required') : null"
        required
      >
        <PasswordInput v-if="method === 'password'" v-model="code" autocomplete="current-password" />
        <CodeInput v-else v-model="code" :letters="method === 'recovery'" />
      </HkFormField>
      <HkButton type="submit" size="lg" :loading="pending">{{ t('auth.factor.submit') }}</HkButton>
      <ResendCode
        v-if="method === 'otp_sms'"
        :wait="sms.wait.value"
        :loading="sms.request.pending.value"
        @send="sendCode"
      />
    </template>
    <ProblemNotice v-if="problem" :problem="problem" />
    <ProblemNotice v-else-if="sms.request.problem.value" :problem="sms.request.problem.value" />

    <div v-if="options.length > 1" class="flex flex-col gap-1 border-t border-subtle pt-4">
      <p class="text-xs text-muted">{{ t('auth.factor.other') }}</p>
      <button
        v-for="other in options.filter((option) => option !== method)"
        :key="other"
        type="button"
        class="min-h-10 rounded-lg px-2 text-start text-sm text-brand hover:bg-hover"
        @click="chosen = other"
      >
        {{ t(`auth.factor.${other}Use`) }}
      </button>
    </div>
  </form>
</template>

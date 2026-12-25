<script setup lang="ts">
import { useApi } from '@hk/auth'
import { HkAlert, HkButton, HkFormField, HkInput } from '@hk/ui'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useStepFocus } from '../../composables/step-focus.ts'
import { useSubmit } from '../../composables/submit.ts'
import AuthFrame from './AuthFrame.vue'
import CodeInput from './CodeInput.vue'
import NewPasswordFields from './NewPasswordFields.vue'
import ResendCode from './ResendCode.vue'
import { useSmsCode } from './sms-code.ts'

/** رمز تازه با کد پیامکی. همهٔ نشست‌های پیشین بسته می‌شود و کاربر با رمز تازه وارد می‌شود. */
const { t } = useI18n()
const api = useApi()
const sms = useSmsCode()
const phone = ref('')
const code = ref('')
const password = ref('')
const tried = ref(false)
const done = ref(false)

const reset = useSubmit(
  async (_key: string, challenge: string) =>
    api.POST('/api/v1/auth/password/reset', {
      body: { challenge, code: code.value, new_password: password.value },
    }),
  () => (done.value = true),
)

const root = ref<HTMLElement | null>(null)
useStepFocus(root, () => [sms.sent.value, done.value].join())

function send(): void {
  tried.value = true
  if (phone.value.trim() === '') return
  tried.value = false
  void sms.request.submit({ purpose: 'password_reset', phone: phone.value })
}
function save(): void {
  tried.value = true
  if (code.value !== '' && password.value !== '' && sms.challenge.value !== null) void reset.submit(sms.challenge.value)
}
</script>

<template>
  <AuthFrame :title="t('auth.reset.title')" :text="done ? undefined : t('auth.reset.text')">
    <div ref="root" class="flex flex-col gap-8">
      <template v-if="done">
        <HkAlert tone="success">{{ t('auth.reset.done') }}</HkAlert>
        <RouterLink to="/login" class="btn-primary btn-lg">{{ t('auth.reset.toLogin') }}</RouterLink>
      </template>
      <form v-else-if="sms.sent.value" class="flex flex-col gap-5" novalidate @submit.prevent="save">
        <HkFormField
          :label="t('auth.code.label')"
          :hint="t('auth.code.hint')"
          :error="tried && code === '' ? t('common.required') : null"
          required
        >
          <CodeInput v-model="code" />
        </HkFormField>
        <NewPasswordFields
          v-model="password"
          :error="reset.errorAt('/new_password') ?? (tried && password === '' ? t('auth.password.twice') : null)"
        />
        <ProblemNotice v-if="reset.problem.value" :problem="reset.problem.value" :pointers="['/new_password']" />
        <HkButton type="submit" size="lg" :loading="reset.pending.value">{{ t('auth.password.save') }}</HkButton>
        <ResendCode :wait="sms.wait.value" :loading="sms.request.pending.value" @send="send" />
      </form>
      <form v-else class="flex flex-col gap-5" novalidate @submit.prevent="send">
        <HkFormField :label="t('auth.login.mobile')" :error="tried ? t('common.required') : null" required>
          <HkInput v-model="phone" size="lg" dir="ltr" name="username" inputmode="tel" autocomplete="username" />
        </HkFormField>
        <ProblemNotice v-if="sms.request.problem.value" :problem="sms.request.problem.value" />
        <HkButton type="submit" size="lg" :loading="sms.request.pending.value">{{ t('auth.code.send') }}</HkButton>
        <RouterLink to="/login" class="btn-ghost">{{ t('auth.login.back') }}</RouterLink>
      </form>
    </div>
  </AuthFrame>
</template>

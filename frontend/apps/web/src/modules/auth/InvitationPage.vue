<script setup lang="ts">
import type { components } from '@hk/api-client'
import { useApi, useSession } from '@hk/auth'
import { HkAlert, HkButton, HkFormField, HkInput, HkLoadingState } from '@hk/ui'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useRouteId } from '../../composables/route-id.ts'
import { useStepFocus } from '../../composables/step-focus.ts'
import { useSubmit } from '../../composables/submit.ts'
import AuthFrame from './AuthFrame.vue'
import CodeInput from './CodeInput.vue'
import NextStep from './NextStep.vue'
import ResendCode from './ResendCode.vue'
import { useSignOut } from './sign-out.ts'
import { useSmsCode } from './sms-code.ts'

/**
 * پیوند دعوت `/invitation/{id}#{token}`. توکن فقط در بخش پس از `#` است، پس با هیچ درخواست صفحه‌ای به سرور نمی‌رود. نخست شمارهٔ
 * دعوت‌شده با کد پیامکی تأیید می‌شود (و اگر آن حساب عامل دوم دارد، با همان)، سپس عضو تازه نام خودش را می‌نویسد. مرورگری که کس
 * دیگری در آن وارد است می‌تواند همین‌جا خارج شود و دعوت را با حساب درست بپذیرد.
 */
type LoginResult = components['schemas']['LoginResult']

const { t } = useI18n()
const api = useApi()
const session = useSession()
const router = useRouter()
const sms = useSmsCode()
const signOut = useSignOut()

const token = location.hash.slice(1)
const id = useRouteId()
const code = ref('')
const name = ref('')
const tried = ref(false)
const next = ref<LoginResult | null>(null)
const changed = ref(false)
/** حسابی که هنوز عضو هیچ کسب‌وکاری نیست نامش را دعوت‌کننده نوشته است */
const isNew = ref(false)
const reading = ref(true)
const readError = ref<unknown>(null)

async function read(): Promise<void> {
  reading.value = true
  readError.value = null
  try {
    await session.load()
    if (session.me !== null) {
      const { data } = await api.GET('/api/v1/me/tenants', { params: { query: { limit: 1 } } })
      isNew.value = data.data.length === 0
      name.value = session.me.display_name
    }
  } catch (error) {
    readError.value = error
  } finally {
    reading.value = false
  }
}
void read()

async function proceed(result: LoginResult): Promise<void> {
  tried.value = false
  code.value = ''
  next.value = result.status === 'ok' ? null : result
  if (result.status === 'ok') await read()
}
const verify = useSubmit(
  async (_key: string, challenge: string) =>
    (await api.POST('/api/v1/auth/otp/verify', { body: { challenge, code: code.value } })).data,
  proceed,
)
function restart(): void {
  next.value = null
  sms.reset()
}
const accept = useSubmit(
  async () =>
    api.POST('/api/v1/core/members/invitations/{id}/accept', {
      params: { path: { id } },
      body: { token, ...(isNew.value ? { display_name: name.value } : {}) },
    }),
  async () => {
    await session.load()
    await router.replace('/') // توکن هم با همین از نوار نشانی می‌رود
  },
)

const signedIn = computed(() => session.me !== null)
const root = ref<HTMLElement | null>(null)
useStepFocus(root, () => [reading.value, signedIn.value, sms.sent.value, next.value?.status].join())

function send(): void {
  tried.value = false
  void sms.request.submit({ purpose: 'invitation', token })
}
function check(): void {
  tried.value = true
  if (code.value !== '' && sms.challenge.value !== null) void verify.submit(sms.challenge.value)
}
/** صفحه از نو بار می‌شود تا داده‌ای از حساب پیشین نماند؛ توکن پس از `#` در همان نشانی است و به جایی فرستاده نمی‌شود */
function switchAccount(): void {
  void signOut(false, () => location.reload())
}
function join(): void {
  tried.value = true
  if (!isNew.value || name.value.trim() !== '') void accept.submit()
}
</script>

<template>
  <AuthFrame :title="t('auth.invitation.title')" :text="t('auth.invitation.text')">
    <HkAlert v-if="token === ''" tone="danger">{{ t('auth.invitation.broken') }}</HkAlert>
    <ProblemNotice v-else-if="readError" :problem="readError" :retry="t('common.actions.retry')" @retry="read" />
    <HkLoadingState v-else-if="reading" :label="t('common.loading')" />
    <div v-else ref="root" class="flex flex-col gap-5">
      <HkAlert v-if="changed && !signedIn" tone="success">{{ t('auth.invitation.passwordChanged') }}</HkAlert>
      <NextStep v-if="next" :result="next" @done="proceed" @changed="[restart(), (changed = true)]" @back="restart" />
      <form v-else-if="signedIn" class="flex flex-col gap-5" novalidate @submit.prevent="join">
        <HkFormField
          v-if="isNew"
          :label="t('auth.invitation.name')"
          :hint="t('auth.invitation.nameHint')"
          :error="tried && name.trim() === '' ? t('common.required') : accept.errorAt('/display_name')"
          required
        >
          <HkInput v-model="name" size="lg" dir="auto" name="name" autocomplete="name" maxlength="200" />
        </HkFormField>
        <p v-else class="text-sm leading-7 text-default">
          {{ t('auth.invitation.as', { name: session.me?.display_name ?? '' }) }}
        </p>
        <ProblemNotice v-if="accept.problem.value" :problem="accept.problem.value" :pointers="['/display_name']" />
        <HkButton type="submit" size="lg" :loading="accept.pending.value">{{ t('auth.invitation.accept') }}</HkButton>
        <HkButton variant="ghost" @click="switchAccount">{{ t('auth.invitation.notMe') }}</HkButton>
      </form>
      <form v-else-if="sms.sent.value" class="flex flex-col gap-5" novalidate @submit.prevent="check">
        <HkFormField
          :label="t('auth.code.label')"
          :hint="t('auth.code.hint')"
          :error="tried && code === '' ? t('common.required') : null"
          required
        >
          <CodeInput v-model="code" />
        </HkFormField>
        <ProblemNotice v-if="verify.problem.value" :problem="verify.problem.value" />
        <HkButton type="submit" size="lg" :loading="verify.pending.value">{{ t('auth.code.check') }}</HkButton>
        <ResendCode :wait="sms.wait.value" :loading="sms.request.pending.value" @send="send" />
      </form>
      <div v-else class="flex flex-col gap-5">
        <p class="text-sm leading-7 text-default">{{ t('auth.invitation.codeText') }}</p>
        <ProblemNotice v-if="sms.request.problem.value" :problem="sms.request.problem.value" />
        <HkButton size="lg" :loading="sms.request.pending.value" @click="send">{{ t('auth.code.send') }}</HkButton>
      </div>
    </div>
  </AuthFrame>
</template>

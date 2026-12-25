<script setup lang="ts">
import { useApi, useSession } from '@hk/auth'
import { HkBadge, HkButton, HkCard, HkFormField, HkModal, toast } from '@hk/ui'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import ConfirmDialog from '../../components/ConfirmDialog.vue'
import PasswordInput from '../../components/PasswordInput.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useSubmit } from '../../composables/submit.ts'
import NewPasswordFields from '../auth/NewPasswordFields.vue'
import RecoveryCodes from '../auth/RecoveryCodes.vue'
import TotpEnroll from '../auth/TotpEnroll.vue'
import ProfileTabs from './ProfileTabs.vue'

/** رمز، برنامهٔ رمزساز و کدهای بازیابی. تأیید تازه‌ای که سرور بخواهد کار پنجرهٔ ورود است، نه این صفحه. */
const { t } = useI18n()
const api = useApi()
const session = useSession()

const old = ref('')
const fresh = ref('')
const tried = ref(false)
/** فیلدهای رمز پس از ذخیره از نو ساخته می‌شوند تا چیزی در صفحه نماند */
const round = ref(0)
const change = useSubmit(
  async () =>
    api.POST('/api/v1/auth/password/change', {
      body: { new_password: fresh.value, ...(session.me?.has_password === true ? { old_password: old.value } : {}) },
    }),
  async () => {
    old.value = ''
    fresh.value = ''
    tried.value = false
    round.value += 1
    toast(t('profile.security.passwordSaved'), 'success')
    await session.load()
  },
)
function savePassword(): void {
  tried.value = true
  if (fresh.value !== '' && (session.me?.has_password !== true || old.value !== '')) void change.submit()
}

const enrolling = ref(false)
const disabling = ref(false)
const replacing = ref(false)
const codes = ref<readonly string[] | null>(null)

async function enrolled(): Promise<void> {
  enrolling.value = false
  toast(t('profile.security.totpOn'), 'success')
  await session.load()
}
async function disabled(): Promise<void> {
  toast(t('profile.security.totpOff'), 'success')
  await session.load()
}
</script>

<template>
  <div class="flex max-w-2xl flex-col gap-6">
    <ProfileTabs />
    <HkCard
      :title="session.me?.has_password ? t('profile.security.change') : t('profile.security.set')"
      :subtitle="t('profile.security.passwordText')"
    >
      <form :key="round" class="flex flex-col gap-5" novalidate @submit.prevent="savePassword">
        <HkFormField
          v-if="session.me?.has_password"
          :label="t('auth.password.current')"
          :error="tried && old === '' ? t('common.required') : change.errorAt('/old_password')"
          required
        >
          <PasswordInput v-model="old" autocomplete="current-password" />
        </HkFormField>
        <NewPasswordFields
          v-model="fresh"
          :error="change.errorAt('/new_password') ?? (tried && fresh === '' ? t('auth.password.twice') : null)"
        />
        <ProblemNotice
          v-if="change.problem.value"
          :problem="change.problem.value"
          :pointers="['/new_password', '/old_password']"
        />
        <HkButton type="submit" class="self-start" :loading="change.pending.value">
          {{ t('auth.password.save') }}
        </HkButton>
      </form>
    </HkCard>

    <HkCard :title="t('profile.security.totp')" :subtitle="t('profile.security.totpText')">
      <template #actions>
        <HkBadge :tone="session.me?.totp_enabled ? 'success' : 'neutral'">
          {{ session.me?.totp_enabled ? t('common.on') : t('common.off') }}
        </HkBadge>
      </template>
      <div class="flex flex-wrap gap-3">
        <template v-if="session.me?.totp_enabled">
          <HkButton variant="ghost" @click="replacing = true">{{ t('profile.security.newCodes') }}</HkButton>
          <HkButton variant="danger" @click="disabling = true">{{ t('profile.security.disable') }}</HkButton>
        </template>
        <HkButton v-else @click="enrolling = true">{{ t('profile.security.enable') }}</HkButton>
      </div>
      <p v-if="session.me?.totp_enabled && session.me.recovery_codes === false" class="mt-4 text-sm text-warning">
        {{ t('profile.security.noCodes') }}
      </p>
    </HkCard>

    <HkModal v-model:open="enrolling" :title="t('auth.totp.title')" size="sm" :close-on-scrim="false">
      <TotpEnroll @done="enrolled" />
    </HkModal>
    <HkModal :open="codes !== null" :title="t('auth.recovery.title')" size="sm" persistent>
      <RecoveryCodes :codes="codes ?? []" @done="codes = null" />
    </HkModal>
    <ConfirmDialog
      v-model:open="replacing"
      :title="t('profile.security.newCodes')"
      :text="t('profile.security.newCodesText')"
      :action="t('profile.security.newCodesAction')"
      :run="async () => (await api.POST('/api/v1/auth/recovery-codes')).data"
      @done="codes = $event.recovery_codes"
    />
    <ConfirmDialog
      v-model:open="disabling"
      :title="t('profile.security.disable')"
      :text="t('profile.security.disableText')"
      :action="t('profile.security.disable')"
      danger
      :run="() => api.DELETE('/api/v1/auth/totp')"
      @done="disabled"
    />
  </div>
</template>

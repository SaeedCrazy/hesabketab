<script setup lang="ts">
import type { components } from '@hk/api-client'
import { useApi, type SecondFactor } from '@hk/auth'
import { HkButton } from '@hk/ui'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useSubmit } from '../../composables/submit.ts'
import FactorForm from './FactorForm.vue'
import NewPasswordFields from './NewPasswordFields.vue'

type LoginResult = components['schemas']['LoginResult']

/**
 * گام دوم هر ورودی که سرور هنوز نشستش را باز نکرده است: عامل دوم، یا رمز تازه‌ای که باید گذاشته شود. ورود با رمز، ورود با پیامک و
 * پذیرفتن دعوت همه از همین‌جا می‌گذرند. بلیت پنج‌دقیقه‌ای فقط در حافظه است.
 */
const props = defineProps<{ result: LoginResult }>()
const emit = defineEmits<{ done: [result: LoginResult]; changed: []; back: [] }>()

const { t } = useI18n()
const api = useApi()
const fresh = ref('')
const replace = useSubmit(
  async () =>
    api.POST('/api/v1/auth/password/reset', {
      body: { mfa_token: props.result.mfa_token ?? '', new_password: fresh.value },
    }),
  () => {
    fresh.value = ''
    emit('changed')
  },
)
const methods = (): readonly SecondFactor[] => props.result.mfa_methods ?? []
</script>

<template>
  <div v-if="result.status === 'mfa_required'" class="flex flex-col gap-6">
    <p class="text-sm leading-7 text-secondary">{{ t('auth.factor.text') }}</p>
    <FactorForm :methods="methods()" :ticket="result.mfa_token ?? ''" @done="emit('done', $event)" />
    <HkButton variant="ghost" @click="emit('back')">{{ t('auth.login.back') }}</HkButton>
  </div>
  <form v-else class="flex flex-col gap-5" novalidate @submit.prevent="fresh !== '' && replace.submit()">
    <p class="text-sm leading-7 text-secondary">{{ t('auth.login.mustChange') }}</p>
    <NewPasswordFields v-model="fresh" :error="replace.errorAt('/new_password')" />
    <ProblemNotice v-if="replace.problem.value" :problem="replace.problem.value" :pointers="['/new_password']" />
    <HkButton type="submit" size="lg" :disabled="fresh === ''" :loading="replace.pending.value">
      {{ t('auth.password.save') }}
    </HkButton>
    <HkButton variant="ghost" @click="emit('back')">{{ t('auth.login.back') }}</HkButton>
  </form>
</template>

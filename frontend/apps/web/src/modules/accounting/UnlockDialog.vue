<script setup lang="ts">
import { HkProblem, type components } from '@hk/api-client'
import { useApi } from '@hk/auth'
import { HkAlert, HkFormField, HkModal, HkTextarea } from '@hk/ui'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useSubmit } from '../../composables/submit.ts'
import type { Period } from './fiscal.ts'

/**
 * باز کردن دورهٔ قفل‌شده دو گام دارد: یکی با دلیل درخواست می‌دهد و نفر دیگری تأیید می‌کند؛ پس از تأیید همین‌جا باز می‌شود و دلیل
 * همان است که تأییدکننده خوانده، پس دوباره پرسیده نمی‌شود.
 */
const props = defineProps<{ period: Period; approved?: components['schemas']['ApprovalRequestSummary'] }>()
const emit = defineEmits<{ close: []; asked: []; opened: [] }>()
const { t } = useI18n()
const api = useApi()
const reason = ref('')
const tried = ref(false)
const params = (key: string) => ({ path: { id: props.period.id }, header: { 'Idempotency-Key': key } })

const ask = useSubmit(
  async (key: string) =>
    api.POST('/api/v1/ledger/fiscal-periods/{id}/unlock-requests', {
      params: params(key),
      body: { reason: reason.value },
    }),
  () => emit('asked'),
)
const unlock = useSubmit(
  async (key: string) =>
    api.POST('/api/v1/ledger/fiscal-periods/{id}/status', {
      params: params(key),
      body: { to: 'closed', override_blockers: false, approval_request_id: props.approved?.id ?? null },
    }),
  () => emit('opened'),
)
const problem = computed(() => ask.problem.value ?? unlock.problem.value)
const noPolicy = computed(() => problem.value instanceof HkProblem && problem.value.is('core.approval.policy_mismatch'))
const short = computed(() => Array.from(reason.value.trim()).length < 5)
function submit(): void {
  if (props.approved !== undefined) return void unlock.submit()
  tried.value = true
  if (!short.value) void ask.submit()
}
</script>

<template>
  <HkModal
    open
    :title="t('accounting.period.unlock.title', { period: period.name })"
    :close-on-scrim="false"
    @update:open="emit('close')"
  >
    <form class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <p class="text-sm leading-7 text-default">
        {{ approved ? t('accounting.unlock.ready') : t('accounting.period.unlock.text') }}
      </p>
      <bdi v-if="approved?.subject_ref" class="rounded-lg bg-sunken px-4 py-3 text-sm">{{ approved.subject_ref }}</bdi>
      <HkFormField
        v-if="!approved"
        :label="t('accounting.period.reason')"
        :hint="t('accounting.unlock.reasonHint')"
        :error="tried && short ? t('accounting.period.reasonShort') : ask.errorAt('/reason')"
        required
      >
        <HkTextarea v-model="reason" :rows="2" maxlength="100" />
      </HkFormField>
      <HkAlert v-if="noPolicy" tone="warning" :title="t('accounting.policy.title')">
        <p>{{ t('accounting.policy.missing') }}</p>
        <RouterLink
          to="/settings/approvals?new=ledger.fiscal_period"
          class="mt-1 inline-block font-medium underline underline-offset-4"
        >
          {{ t('accounting.policy.create') }}
        </RouterLink>
      </HkAlert>
      <ProblemNotice v-else-if="problem" :problem="problem" :pointers="['/reason']" />
      <FormActions
        :label="approved ? t('accounting.period.unlock.action') : t('accounting.unlock.ask')"
        :pending="ask.pending.value || unlock.pending.value"
        :slow="ask.slow.value || unlock.slow.value"
        cancel
        @cancel="emit('close')"
      />
    </form>
  </HkModal>
</template>

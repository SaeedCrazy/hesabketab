<script setup lang="ts">
import { HkProblem } from '@hk/api-client'
import { useApi } from '@hk/auth'
import { HkAlert, HkFormField, HkModal, HkTextarea } from '@hk/ui'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { localLink } from '../../components/setup-tasks.ts'
import { useFormat } from '../../composables/format.ts'
import { useNames } from '../../composables/names.ts'
import { useSubmit } from '../../composables/submit.ts'
import { useTextOr } from '../../composables/maybe-text.ts'
import type { Period, Step } from './fiscal.ts'

/**
 * بستن، باز کردن یا قفل کردن یک دوره. کار ناتمام بخش‌های دیگر (مثلاً شیفت باز صندوق) نشان داده می‌شود و کاربر با نوشتن دلیل
 * می‌تواند آگاهانه از آن بگذرد؛ دلیل در تاریخچه می‌ماند.
 */
const props = defineProps<{ period: Period; step: Step; warn: string }>()
const emit = defineEmits<{ close: []; done: [] }>()
const { t } = useI18n()
const textOr = useTextOr()
const { digits } = useFormat()
const names = useNames()
const api = useApi()

interface Blocker {
  readonly module: string
  readonly code: string
  readonly count: number
  readonly ref: string | null
  readonly link: string | null
}
const isBlocker = (value: unknown): value is Blocker =>
  typeof value === 'object' && value !== null && 'module' in value && 'count' in value

const reason = ref('')
const tried = ref(false)
const save = useSubmit(
  async (key: string, override: boolean) =>
    api.POST('/api/v1/ledger/fiscal-periods/{id}/status', {
      params: { path: { id: props.period.id }, header: { 'Idempotency-Key': key } },
      body: {
        to: props.step.to,
        ...(reason.value.trim() === '' ? {} : { reason: reason.value }),
        override_blockers: override,
      },
    }),
  () => emit('done'),
)
const known = computed(() => (save.problem.value instanceof HkProblem ? save.problem.value : null))
const blockers = ref<readonly Blocker[]>([])
const refused = computed(() => {
  const found = known.value
  if (found?.is('ledger.period.transition_not_allowed') !== true) return null
  return textOr(`accounting.period.refused.${String(found.params['reason'])}`, null)
})
const needsReason = computed(() => props.step.needsReason || blockers.value.length > 0)
const short = computed(() => needsReason.value && Array.from(reason.value.trim()).length < 5)

async function submit(): Promise<void> {
  tried.value = true
  if (short.value) return
  await save.submit(blockers.value.length > 0)
  const found = known.value
  if (found?.is('ledger.period.close_blocked') !== true) return
  const listed = found.params['blockers']
  blockers.value = Array.isArray(listed) ? listed.filter(isBlocker) : []
  tried.value = false
}
</script>

<template>
  <HkModal
    open
    :title="t(`accounting.period.${step.name}.title`, { period: period.name })"
    :close-on-scrim="false"
    @update:open="emit('close')"
  >
    <form class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <p class="text-sm leading-7 text-default">{{ t(`accounting.period.${step.name}.text`) }}</p>
      <HkAlert v-if="warn" tone="warning" :live="false">{{ warn }}</HkAlert>
      <HkAlert v-if="blockers.length > 0" tone="warning" :title="t('accounting.period.blocked')">
        <ul class="list-disc ps-5">
          <li v-for="item in blockers" :key="item.module + item.code">
            {{ t('accounting.period.blocker', { module: names.module(item.module), count: digits(item.count) }) }}
            <RouterLink v-if="item.link && localLink(item.link)" :to="item.link" class="underline underline-offset-4">
              {{ item.ref ?? t('accounting.period.see') }}
            </RouterLink>
            <bdi v-else-if="item.ref">{{ item.ref }}</bdi>
          </li>
        </ul>
        <p>{{ t('accounting.period.blockedText') }}</p>
      </HkAlert>
      <HkFormField
        v-if="needsReason"
        :label="t('accounting.period.reason')"
        :hint="t('accounting.period.reasonHint')"
        :error="tried && short ? t('accounting.period.reasonShort') : save.errorAt('/reason')"
        required
      >
        <HkTextarea v-model="reason" :rows="2" maxlength="500" />
      </HkFormField>
      <HkAlert v-if="refused" tone="danger">{{ refused }}</HkAlert>
      <ProblemNotice
        v-else-if="save.problem.value && !known?.is('ledger.period.close_blocked')"
        :problem="save.problem.value"
        :pointers="['/reason']"
      />
      <FormActions
        :label="blockers.length > 0 ? t('accounting.period.anyway') : t(`accounting.period.${step.name}.action`)"
        :pending="save.pending.value"
        :slow="save.slow.value"
        cancel
        @cancel="emit('close')"
      />
    </form>
  </HkModal>
</template>

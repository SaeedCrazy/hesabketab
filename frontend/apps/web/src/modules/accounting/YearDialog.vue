<script setup lang="ts">
import { useApi, useCompany } from '@hk/auth'
import type { IsoDate } from '@hk/jalali'
import { HkAlert, HkFormField, HkInput, HkModal, HkSelect } from '@hk/ui'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import FormActions from '../../components/FormActions.vue'
import JalaliDateField from '../../components/JalaliDateField.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useFormat } from '../../composables/format.ts'
import { useSubmit } from '../../composables/submit.ts'
import { proposeYear, type Year, type YearSummary } from './fiscal.ts'

const props = defineProps<{ years: readonly YearSummary[] }>()
const emit = defineEmits<{ close: []; saved: [year: Year] }>()
const { t } = useI18n()
const { digits } = useFormat()
const api = useApi()
const company = useCompany()
const id = company.current?.id

const proposal = proposeYear(props.years)
const code = ref(digits(proposal.code))
const start = ref<IsoDate | null>(proposal.start)
const end = ref<IsoDate | null>(proposal.end)
const scheme = ref<'jalali_month' | 'jalali_quarter'>('jalali_month')
const tried = ref(false)
const schemes = computed(() =>
  (['jalali_month', 'jalali_quarter'] as const).map((value) => ({
    value,
    label: t(`accounting.years.scheme.${value}`),
  })),
)
const save = useSubmit(
  async (key: string) => {
    if (id === undefined || start.value === null || end.value === null) throw new Error('incomplete')
    const { data } = await api.POST('/api/v1/ledger/companies/{id}/fiscal-years', {
      params: { path: { id }, header: { 'Idempotency-Key': key } },
      body: { code: code.value, start_date: start.value, end_date: end.value, scheme: scheme.value },
    })
    return data
  },
  (year) => emit('saved', year),
)
const missing = (value: string | null): string | null =>
  tried.value && (value ?? '').trim() === '' ? t('common.required') : null
function submit(): void {
  tried.value = true
  if (code.value.trim() !== '' && start.value !== null && end.value !== null) void save.submit()
}
</script>

<template>
  <HkModal open :title="t('accounting.years.create')" :close-on-scrim="false" @update:open="emit('close')">
    <form class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <div class="grid gap-5 sm:grid-cols-2">
        <JalaliDateField
          v-model="start"
          :label="t('settings.company.yearStart')"
          :error="missing(start) ?? save.errorAt('/start_date')"
          required
        />
        <JalaliDateField
          v-model="end"
          :label="t('settings.company.yearEnd')"
          :error="missing(end) ?? save.errorAt('/end_date')"
          required
        />
      </div>
      <HkFormField
        :label="t('accounting.years.code')"
        :hint="t('accounting.years.codeHint')"
        :error="missing(code) ?? save.errorAt('/code')"
        class="max-w-xs"
        required
      >
        <HkInput v-model="code" dir="ltr" maxlength="20" autocomplete="off" />
      </HkFormField>
      <HkFormField :label="t('accounting.years.schemeLabel')" :hint="t('accounting.years.schemeHint')">
        <HkSelect v-model="scheme" :options="schemes" />
      </HkFormField>
      <HkAlert tone="warning" :live="false">{{ t('settings.company.firstYearText') }}</HkAlert>
      <ProblemNotice
        v-if="save.problem.value"
        :problem="save.problem.value"
        :pointers="['/start_date', '/end_date', '/code']"
      />
      <FormActions
        :label="t('accounting.years.create')"
        :pending="save.pending.value"
        :slow="save.slow.value"
        cancel
        @cancel="emit('close')"
      />
    </form>
  </HkModal>
</template>

<script setup lang="ts">
import { useApi } from '@hk/auth'
import type { IsoDate } from '@hk/jalali'
import { HkAlert, HkFormField, HkInput, HkModal, HkSelect } from '@hk/ui'
import { computed, ref, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag } from '../../app/queries.ts'
import FormActions from '../../components/FormActions.vue'
import JalaliDateField from '../../components/JalaliDateField.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useSubmit } from '../../composables/submit.ts'
import { currentJalaliYear, nextCode, type CompanyRow } from './companies.ts'

/** ساختن یا ویرایش شرکت. شرکت تازه همان‌جا نخستین سال مالی را می‌گیرد، چون بی آن هیچ سندی ثبت نمی‌شود. */
const open = defineModel<boolean>('open', { required: true })
const props = defineProps<{ company: CompanyRow | null; others: readonly CompanyRow[] }>()
const emit = defineEmits<{ saved: [row: CompanyRow]; stale: [] }>()

const { t } = useI18n()
const api = useApi()

const row = shallowRef<CompanyRow | null>(null)
const name = ref('')
const code = ref('')
const kind = ref<CompanyRow['entity_type']>('legal')
const legalName = ref('')
const nationalId = ref('')
const economicCode = ref('')
const start = ref<IsoDate | null>(null)
const end = ref<IsoDate | null>(null)
const tried = ref(false)

const kinds = computed(() => [
  { value: 'legal' as const, label: t('settings.company.legal') },
  { value: 'natural' as const, label: t('settings.company.natural') },
])

/** در ساختن، فیلد خالی فرستاده نمی‌شود؛ در ویرایش خالی یعنی «پاک شود». */
const orNull = (value: string): string | null => (value.trim() === '' ? null : value)
const save = useSubmit(
  async (key: string) => {
    const details = {
      name: name.value,
      entity_type: kind.value,
      legal_name: orNull(legalName.value),
      national_id: orNull(nationalId.value),
      economic_code: orNull(economicCode.value),
    }
    if (row.value !== null) {
      const params = {
        path: { id: row.value.id },
        header: { 'If-Match': etag(row.value), 'Idempotency-Key': key },
      }
      return (await api.PATCH('/api/v1/core/companies/{id}', { params, body: details })).data
    }
    if (start.value === null || end.value === null) throw new Error('no fiscal year')
    const { data } = await api.POST('/api/v1/core/companies', {
      params: { header: { 'Idempotency-Key': key } },
      body: { ...details, code: code.value, first_fiscal_year: { start_date: start.value, end_date: end.value } },
    })
    return data
  },
  (saved) => {
    open.value = false
    emit('saved', saved)
  },
)

watch(open, (now) => {
  save.reset()
  if (!now) return
  const found = props.company
  const year = currentJalaliYear()
  row.value = found
  name.value = found?.name ?? ''
  code.value = found?.code ?? nextCode(props.others)
  kind.value = found?.entity_type ?? 'legal'
  legalName.value = found?.legal_name ?? ''
  nationalId.value = found?.national_id ?? ''
  economicCode.value = found?.economic_code ?? ''
  start.value = year.start_date
  end.value = year.end_date
  tried.value = false
})
const missing = (value: string | null): string | null =>
  tried.value && (value ?? '').trim() === '' ? t('common.required') : null
function submit(): void {
  tried.value = true
  const dated = row.value !== null || (start.value !== null && end.value !== null)
  if (name.value.trim() !== '' && code.value.trim() !== '' && dated) void save.submit()
}
const FIELDS = ['/name', '/code', '/legal_name', '/national_id', '/economic_code', '/first_fiscal_year']
</script>

<template>
  <HkModal
    v-model:open="open"
    :title="row === null ? t('settings.companies.create') : t('settings.company.edit')"
    :close-on-scrim="false"
  >
    <form class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <HkFormField
        :label="t('settings.company.name')"
        :hint="t('settings.company.nameHint')"
        :error="missing(name) ?? save.errorAt('/name')"
        required
      >
        <HkInput v-model="name" dir="auto" maxlength="200" autocomplete="off" />
      </HkFormField>
      <HkFormField
        v-if="row === null"
        :label="t('settings.company.code')"
        :hint="t('settings.company.codeHint')"
        :error="missing(code) ?? save.errorAt('/code')"
        required
      >
        <HkInput v-model="code" dir="ltr" maxlength="32" autocomplete="off" />
      </HkFormField>
      <HkFormField :label="t('settings.company.kind')">
        <HkSelect v-model="kind" :options="kinds" />
      </HkFormField>
      <HkFormField
        v-if="kind === 'legal'"
        :label="`${t('settings.company.legalName')} (${t('common.optional')})`"
        :error="save.errorAt('/legal_name')"
      >
        <HkInput v-model="legalName" dir="auto" maxlength="200" autocomplete="off" />
      </HkFormField>
      <div class="grid gap-5 sm:grid-cols-2">
        <HkFormField
          :label="`${kind === 'legal' ? t('settings.company.nationalId') : t('settings.company.nationalCode')} (${t('common.optional')})`"
          :hint="kind === 'legal' ? t('settings.company.nationalIdHint') : t('settings.company.nationalCodeHint')"
          :error="save.errorAt('/national_id')"
        >
          <HkInput v-model="nationalId" dir="ltr" inputmode="numeric" maxlength="20" autocomplete="off" />
        </HkFormField>
        <HkFormField
          :label="`${t('settings.company.economicCode')} (${t('common.optional')})`"
          :hint="t('settings.company.economicCodeHint')"
          :error="save.errorAt('/economic_code')"
        >
          <HkInput v-model="economicCode" dir="ltr" inputmode="numeric" maxlength="24" autocomplete="off" />
        </HkFormField>
      </div>
      <fieldset v-if="row === null" class="flex flex-col gap-4">
        <legend class="mb-3 text-sm font-bold text-strong">{{ t('settings.company.firstYear') }}</legend>
        <div class="grid gap-5 sm:grid-cols-2">
          <JalaliDateField
            v-model="start"
            :label="t('settings.company.yearStart')"
            :error="missing(start) ?? save.errorAt('/first_fiscal_year')"
            required
          />
          <JalaliDateField v-model="end" :label="t('settings.company.yearEnd')" :error="missing(end)" required />
        </div>
        <HkAlert tone="warning" :live="false">{{ t('settings.company.firstYearText') }}</HkAlert>
      </fieldset>
      <ProblemNotice
        v-if="save.problem.value"
        :problem="save.problem.value"
        :pointers="FIELDS"
        @retry="emit('stale')"
      />
      <FormActions
        :label="t('common.actions.save')"
        :pending="save.pending.value"
        :slow="save.slow.value"
        cancel
        @cancel="open = false"
      />
    </form>
  </HkModal>
</template>

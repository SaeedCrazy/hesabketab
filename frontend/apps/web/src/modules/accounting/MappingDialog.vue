<script setup lang="ts">
import type { IsoDate } from '@hk/api-client'
import { useApi, useCompany } from '@hk/auth'
import { addDays, todayIso } from '@hk/jalali'
import { HkAlert, HkCombobox, HkFormField, HkModal } from '@hk/ui'
import { useQuery } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag, REFERENCE } from '../../app/queries.ts'
import FormActions from '../../components/FormActions.vue'
import JalaliDateField from '../../components/JalaliDateField.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import { useSubmit } from '../../composables/submit.ts'
import { chartKey, readTree } from './chart.ts'
import type { PostingKey, PostingRule } from './mapping.ts'

/**
 * حساب پیش‌فرض یک کار. بی تاریخ، از همین حالا عوض می‌شود؛ با تاریخ، حساب تازه از همان روز جای قبلی را می‌گیرد. سندهای ثبت‌شده در هر
 * دو حالت دست نمی‌خورند.
 */
const props = defineProps<{ posting: PostingKey; rule: PostingRule | undefined; suggested: string | null }>()
const emit = defineEmits<{ close: []; saved: []; stale: [] }>()
const { t } = useI18n()
const { digits } = useFormat()
const api = useApi()
const company = useCompany()
const id = company.current?.id

const accounts = useQuery({
  queryKey: chartKey(id),
  queryFn: ({ signal }) => {
    if (id === undefined) throw new Error('no company')
    return readTree(api, id, signal)
  },
  staleTime: REFERENCE,
})
const options = computed(() =>
  (accounts.data.value ?? [])
    .filter(
      (account) =>
        account.kind === 'posting' &&
        account.is_active &&
        props.posting.expected_account_types.includes(account.account_type),
    )
    .map((account) => ({
      value: account.id,
      label: `${digits(account.code)} ${account.name}`,
      search: account.code,
    })),
)
const chosen = ref<string | null>(props.rule?.account_id ?? props.suggested)
const from = ref<IsoDate | null>(null)
const badFrom = ref(false)
const tried = ref(false)
/** کد و قاعده از لحظهٔ باز شدن پنجره؛ تغییر هم‌زمان نفر دیگر با ۴۱۲ دیده می‌شود */
const base = props.rule

/** قاعدهٔ بی‌تاریخ: همان پیش‌فرض سرور، از همیشه تا همیشه */
const ALWAYS = { from: '1900-01-01' as IsoDate, to: '9999-12-31' as IsoDate }
const save = useSubmit(
  async (key: string): Promise<unknown> => {
    const account = (accounts.data.value ?? []).find((item) => item.id === chosen.value)
    if (account === undefined || id === undefined) throw new Error('no account')
    if (base === undefined) {
      return api.POST('/api/v1/ledger/companies/{id}/posting-rules', {
        params: { path: { id }, header: { 'Idempotency-Key': key } },
        body: {
          posting_key: props.posting.key,
          account_id: account.id,
          priority: 100,
          valid_from: ALWAYS.from,
          valid_to: ALWAYS.to,
        },
      })
    }
    return api.PATCH('/api/v1/ledger/posting-rules/{id}', {
      params: { path: { id: base.id }, header: { 'If-Match': etag(base), 'Idempotency-Key': key } },
      body:
        from.value === null
          ? { account_id: account.id }
          : { successor_account_id: account.id, valid_to: addDays(from.value, -1) },
    })
  },
  () => emit('saved'),
)
const unchanged = computed(() => base !== undefined && chosen.value === base.account_id)
const past = computed(() => from.value !== null && from.value <= todayIso())
function submit(): void {
  tried.value = true
  if (chosen.value !== null && !unchanged.value && !past.value && !badFrom.value) void save.submit()
}
</script>

<template>
  <HkModal
    open
    :title="posting.name_fa"
    :description="t('accounting.mapping.dialogText')"
    :close-on-scrim="false"
    @update:open="emit('close')"
  >
    <QueryState :query="accounts">
      <form class="flex flex-col gap-5" novalidate @submit.prevent="submit">
        <HkFormField
          :label="t('accounting.mapping.account')"
          :error="
            tried && chosen === null
              ? t('common.required')
              : (save.errorAt('/account_id') ?? save.errorAt('/successor_account_id'))
          "
          required
        >
          <HkCombobox v-model="chosen" :options="options" />
        </HkFormField>
        <JalaliDateField
          v-if="base"
          v-model="from"
          v-model:invalid="badFrom"
          class="max-w-xs"
          :label="`${t('accounting.mapping.from')} (${t('common.optional')})`"
          :hint="t('accounting.mapping.fromHint')"
          :error="past ? t('accounting.mapping.fromPast') : save.errorAt('/valid_to')"
        />
        <HkAlert v-if="!base && !posting.is_required" :live="false">{{ t('accounting.mapping.firstTime') }}</HkAlert>
        <ProblemNotice
          v-if="save.problem.value"
          :problem="save.problem.value"
          :pointers="['/account_id', '/successor_account_id', '/valid_to']"
          @retry="emit('stale')"
        />
        <FormActions
          :label="t('common.actions.save')"
          :pending="save.pending.value"
          :slow="save.slow.value"
          :disabled="unchanged"
          cancel
          @cancel="emit('close')"
        />
      </form>
    </QueryState>
  </HkModal>
</template>

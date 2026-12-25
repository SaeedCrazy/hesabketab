<script setup lang="ts">
import { HkProblem, type components } from '@hk/api-client'
import { useApi, useCompany } from '@hk/auth'
import { HkFormField, HkInput, HkLoadingState, HkModal, HkSelect, HkTextarea } from '@hk/ui'
import { useQuery } from '@tanstack/vue-query'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag, REFERENCE } from '../../app/queries.ts'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useFormat } from '../../composables/format.ts'
import { useSubmit } from '../../composables/submit.ts'
import { nextAccountCode, type Account, type AccountNode } from './chart.ts'

/**
 * حساب تازه یا ویرایش یک حساب. کد از روی حساب‌های کنارش پیشنهاد می‌شود. جای حساب در ترازنامه یا سود و زیان را سرور از همان
 * حساب‌ها برمی‌دارد و فقط وقتی معلوم نیست فهرست سطرها را می‌فرستد؛ همان وقت این‌جا پرسیده می‌شود.
 */
type Type = AccountNode['account_type']
type Nature = AccountNode['nature']
type Kind = AccountNode['kind']
type Policy = Account['currency_policy']

const props = defineProps<{ account?: Account; parent?: AccountNode | null; accounts: readonly AccountNode[] }>()
const emit = defineEmits<{ close: []; saved: [account: Account]; stale: [] }>()

const { t } = useI18n()
const { digits } = useFormat()
const api = useApi()
const company = useCompany()
const companyId = company.current?.id
/** نسخه‌ای که فرم از رویش پر شده است. خود `account` با خواندن دوبارهٔ پس‌زمینه عوض می‌شود و نسخهٔ تازه‌اش تغییر دیگری را می‌پوشاند. */
const base = props.account

const parent = props.parent ?? null
const siblings = props.accounts.filter((item) => item.parent_id === (parent?.id ?? null))
const levels = useQuery({
  queryKey: ['ledger.levels', companyId],
  queryFn: async ({ signal }) => {
    if (companyId === undefined) throw new Error('no company')
    const params = { path: { id: companyId } }
    return (await api.GET('/api/v1/ledger/companies/{id}/coa/levels', { params, signal })).data
  },
  staleTime: REFERENCE,
  enabled: props.account === undefined,
})
const lowest = computed(() => Math.max(1, ...(levels.data.value?.levels ?? []).map((item) => item.level_no)))

const TYPES: readonly Type[] = ['asset', 'liability', 'equity', 'income', 'expense', 'memo']
const code = ref(props.account?.code ?? '')
const name = ref(props.account?.name ?? '')
const kind = ref<Kind>(props.account?.kind ?? 'posting')
const type = ref<Type>(props.account?.account_type ?? parent?.account_type ?? 'asset')
const nature = ref<Nature | 'auto'>(props.account?.nature ?? 'auto')
const currency = ref<Policy>(props.account?.currency_policy ?? 'base_only')
const description = ref(props.account?.description ?? '')
const tag = ref('')
const tried = ref(false)
watch(
  () => levels.data.value,
  (found) => {
    if (found === undefined || code.value !== '') return
    code.value = digits(nextAccountCode(parent, siblings, found))
    if ((parent?.level ?? 0) + 1 < lowest.value) kind.value = 'group'
  },
  { immediate: true },
)

const types = computed(() => TYPES.map((value) => ({ value, label: t(`accounting.account.type.${value}`) })))
const kinds = computed(() =>
  (['posting', 'group'] as const).map((value) => ({ value, label: t(`accounting.account.kind.${value}`) })),
)
const natures = computed(() => [
  ...(props.account === undefined ? [{ value: 'auto' as const, label: t('accounting.account.nature.auto') }] : []),
  ...(['debit', 'credit', 'none'] as const).map((value) => ({ value, label: t(`accounting.account.nature.${value}`) })),
])
const currencies = computed(() =>
  (['base_only', 'any'] as const).map((value) => ({ value, label: t(`accounting.account.currency.${value}`) })),
)

const save = useSubmit(
  async (key: string) => {
    const shared = {
      name: name.value,
      ...(currency.value === 'fixed' ? {} : { currency_policy: currency.value }),
      ...(tag.value === '' ? {} : { tags: [...(base?.tags ?? []).filter(notStatement), tag.value] }),
      description: description.value.trim() === '' ? null : description.value,
      ...(nature.value === 'auto' ? {} : { nature: nature.value }),
    }
    if (base !== undefined) {
      // فقط آنچه عوض شده: ماهیت و سیاست ارز حسابی که سند دارد دیگر عوض نمی‌شود و فرستادن همان مقدار هم رد می‌شد
      const body = Object.fromEntries(
        Object.entries(shared).filter(([field, value]) => value !== base[field as keyof typeof shared]),
      )
      if (Object.keys(body).length === 0) return base
      const params = { path: { id: base.id }, header: { 'If-Match': etag(base), 'Idempotency-Key': key } }
      return (await api.PATCH('/api/v1/ledger/accounts/{id}', { params, body })).data
    }
    if (companyId === undefined) throw new Error('no company')
    const { data } = await api.POST('/api/v1/ledger/companies/{id}/accounts', {
      params: { path: { id: companyId }, header: { 'Idempotency-Key': key } },
      body: {
        ...shared,
        currency_policy: currency.value === 'fixed' ? 'base_only' : currency.value,
        code: code.value,
        kind: kind.value,
        posting_policy: 'open',
        branch_rule: 'optional',
        revalue_fx: false,
        parent_id: parent?.id ?? null,
        ...(parent === null ? { account_type: type.value } : {}),
      },
    })
    return data
  },
  (saved) => emit('saved', saved),
)
const notStatement = (one: string): boolean => !one.startsWith('bs.') && !one.startsWith('pl.')

type Row = { readonly label: string; readonly tags: readonly string[] }
const isRow = (value: unknown): value is Row =>
  typeof value === 'object' && value !== null && 'label' in value && 'tags' in value
const rows = ref<readonly { value: string; label: string }[]>([])
const place = computed(() => {
  const found = save.problem.value
  return found instanceof HkProblem && found.is('ledger.account.statement_row') ? found : null
})
watch(place, (found) => {
  const offered = found?.params['rows']
  if (!Array.isArray(offered)) return
  rows.value = [
    { value: '', label: t('accounting.account.chooseRow') },
    ...offered.filter(isRow).map((row) => ({ value: row.tags[0] ?? '', label: row.label })),
  ]
})

const missing = (value: string): string | null => (tried.value && value.trim() === '' ? t('common.required') : null)
function submit(): void {
  tried.value = true
  if (name.value.trim() !== '' && code.value.trim() !== '') void save.submit()
}
const FIELDS = ['/code', '/name', '/nature', '/account_type', '/tags', '/kind', '/currency_policy'] satisfies string[]
type Pointer = keyof components['schemas']['AccountIn']
const errorAt = (field: Pointer): string | null => save.errorAt(`/${field}`)
</script>

<template>
  <HkModal
    open
    :title="account ? t('accounting.account.edit') : t('accounting.account.create')"
    :description="parent ? t('accounting.account.under', { name: parent.name }) : undefined"
    :close-on-scrim="false"
    @update:open="emit('close')"
  >
    <HkLoadingState v-if="!account && levels.isPending.value" :label="t('common.loading')" />
    <ProblemNotice v-else-if="levels.error.value" :problem="levels.error.value" />
    <form v-else class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <HkFormField :label="t('accounting.account.name')" :error="missing(name) ?? errorAt('name')" required>
        <HkInput v-model="name" dir="auto" maxlength="200" autocomplete="off" />
      </HkFormField>
      <HkFormField
        v-if="!account"
        :label="t('accounting.account.code')"
        :hint="t('accounting.account.codeHint')"
        :error="missing(code) ?? errorAt('code')"
        class="max-w-xs"
        required
      >
        <HkInput v-model="code" dir="ltr" inputmode="numeric" maxlength="40" autocomplete="off" />
      </HkFormField>
      <HkFormField
        v-if="!account && !parent"
        :label="t('accounting.account.typeLabel')"
        :error="errorAt('account_type')"
      >
        <HkSelect v-model="type" :options="types" />
      </HkFormField>
      <HkFormField
        v-if="!account"
        :label="t('accounting.account.kindLabel')"
        :hint="t(`accounting.account.kindHint.${kind}`)"
        :error="errorAt('kind')"
      >
        <HkSelect v-model="kind" :options="kinds" />
      </HkFormField>
      <HkFormField
        v-if="rows.length > 0"
        :label="t('accounting.account.row')"
        :hint="t('accounting.account.rowHint')"
        :error="tag === '' ? t('common.required') : errorAt('tags')"
        required
      >
        <HkSelect v-model="tag" :options="rows" />
      </HkFormField>
      <details class="rounded-xl border border-subtle px-4 py-2">
        <summary class="min-h-9 cursor-pointer py-2 text-sm font-medium text-secondary">
          {{ t('accounting.account.more') }}
        </summary>
        <div class="flex flex-col gap-5 pb-3 pt-3">
          <HkFormField
            :label="t('accounting.account.natureLabel')"
            :hint="t('accounting.account.natureHint')"
            :error="errorAt('nature')"
          >
            <HkSelect v-model="nature" :options="natures" />
          </HkFormField>
          <HkFormField
            v-if="kind === 'posting' && currency !== 'fixed'"
            :label="t('accounting.account.currencyLabel')"
            :error="errorAt('currency_policy')"
          >
            <HkSelect v-model="currency" :options="currencies" />
          </HkFormField>
          <HkFormField :label="t('accounting.account.description')">
            <HkTextarea v-model="description" :rows="2" maxlength="1000" />
          </HkFormField>
        </div>
      </details>
      <ProblemNotice
        v-if="save.problem.value && !(place && rows.length > 0)"
        :problem="save.problem.value"
        :pointers="FIELDS"
        @retry="emit('stale')"
      />
      <FormActions
        :label="t('common.actions.save')"
        :pending="save.pending.value"
        :slow="save.slow.value"
        cancel
        @cancel="emit('close')"
      />
    </form>
  </HkModal>
</template>

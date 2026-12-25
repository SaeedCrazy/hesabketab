<script setup lang="ts">
import { useApi, useCompany } from '@hk/auth'
import { HkCheckbox, HkCombobox, HkFormField, HkInput, HkModal, HkSelect } from '@hk/ui'
import { useQuery } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag, readAll } from '../../app/queries.ts'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useSubmit } from '../../composables/submit.ts'
import type { DimensionType, DimensionValue } from './dimensions.ts'

const props = defineProps<{ type: DimensionType; value?: DimensionValue }>()
const emit = defineEmits<{ close: []; saved: []; stale: [] }>()
const { t } = useI18n()
const api = useApi()
const company = useCompany()

const code = ref(props.value?.code ?? '')
const name = ref(props.value?.name ?? '')
const where = ref('')
/** شناسهٔ خود گروه، نه ردیفش: تا فهرست گروه‌ها نیامده یا اگر نیاید، جای مقدار دست نمی‌خورد */
const parent = ref<string | null>(props.value?.parent_id ?? null)
const group = ref(false)
const active = ref(props.value?.is_active ?? true)
const tried = ref(false)

const groups = useQuery({
  queryKey: ['ledger.dimension-values', props.type.id, 'groups'],
  queryFn: ({ signal }) =>
    readAll(async (page) => {
      const params = { path: { type_id: props.type.id }, query: { is_group: true, ...page } }
      return (await api.GET('/api/v1/ledger/dimension-types/{type_id}/values', { params, signal })).data
    }),
  enabled: props.type.is_hierarchical,
})
const parents = computed(() =>
  (groups.data.value ?? [])
    // گروه خاموش انتخاب تازه نیست، ولی اگر جای کنونی همین مقدار است باید دیده شود
    .filter((item) => item.id !== props.value?.id && (item.is_active || item.id === props.value?.parent_id))
    .map((item) => ({ value: item.id, label: item.name, search: item.code })),
)
const places = computed(() => [
  { value: '', label: t('accounting.dimensions.everywhere') },
  ...company.companies.map((item) => ({ value: item.id, label: item.name })),
])

const save = useSubmit(
  async (key: string) => {
    const under = parent.value as DimensionValue['parent_id']
    const row = props.value
    if (row !== undefined) {
      const params = { path: { id: row.id }, header: { 'If-Match': etag(row), 'Idempotency-Key': key } }
      const body = {
        code: code.value,
        name: name.value,
        ...(under === row.parent_id ? {} : { parent_id: under }),
        ...(active.value === row.is_active ? {} : { is_active: active.value }),
      }
      return api.PATCH('/api/v1/ledger/dimension-values/{id}', { params, body })
    }
    return api.POST('/api/v1/ledger/dimension-types/{type_id}/values', {
      params: { path: { type_id: props.type.id }, header: { 'Idempotency-Key': key } },
      body: {
        code: code.value,
        name: name.value,
        is_group: group.value,
        parent_id: under,
        company_id: company.companies.find((item) => item.id === where.value)?.id ?? null,
      },
    })
  },
  () => emit('saved'),
)
const missing = (value: string): string | null => (tried.value && value.trim() === '' ? t('common.required') : null)
function submit(): void {
  tried.value = true
  if (code.value.trim() !== '' && name.value.trim() !== '') void save.submit()
}
</script>

<template>
  <HkModal
    open
    :title="value ? t('accounting.dimensions.editValue') : t('accounting.dimensions.add', { type: type.name })"
    :close-on-scrim="false"
    @update:open="emit('close')"
  >
    <form class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <HkFormField :label="t('accounting.dimensions.name')" :error="missing(name) ?? save.errorAt('/name')" required>
        <HkInput v-model="name" dir="auto" maxlength="200" autocomplete="off" />
      </HkFormField>
      <HkFormField
        :label="t('accounting.dimensions.code')"
        :hint="t('accounting.dimensions.codeHint')"
        :error="missing(code) ?? save.errorAt('/code')"
        class="max-w-xs"
        required
      >
        <HkInput v-model="code" dir="ltr" maxlength="40" autocomplete="off" />
      </HkFormField>
      <HkFormField v-if="!value && company.companies.length > 1" :label="t('accounting.dimensions.where')">
        <HkSelect v-model="where" :options="places" />
      </HkFormField>
      <template v-if="type.is_hierarchical">
        <ProblemNotice
          v-if="groups.error.value"
          :problem="groups.error.value"
          :retry="t('common.actions.retry')"
          @retry="groups.refetch()"
        />
        <HkFormField
          v-if="parents.length > 0"
          :label="`${t('accounting.dimensions.parent')} (${t('common.optional')})`"
          :error="save.errorAt('/parent_id')"
        >
          <HkCombobox v-model="parent" :options="parents" />
        </HkFormField>
        <HkCheckbox
          v-if="!value"
          v-model="group"
          :label="t('accounting.dimensions.isGroup')"
          :hint="t('accounting.dimensions.isGroupHint')"
        />
      </template>
      <HkCheckbox v-if="value" v-model="active" :label="t('accounting.dimensions.inUse')" />
      <ProblemNotice
        v-if="save.problem.value"
        :problem="save.problem.value"
        :pointers="['/name', '/code', '/parent_id']"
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

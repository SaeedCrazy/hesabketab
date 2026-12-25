<script setup lang="ts">
import { useApi } from '@hk/auth'
import { HkCheckbox, HkFormField, HkInput, HkModal } from '@hk/ui'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag } from '../../app/queries.ts'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useSubmit } from '../../composables/submit.ts'
import { freeCode, freeSlot, isOwn, type DimensionType } from './dimensions.ts'

const props = defineProps<{ type?: DimensionType; types: readonly DimensionType[] }>()
const emit = defineEmits<{ close: []; saved: [row: DimensionType]; stale: [] }>()
const { t } = useI18n()
const api = useApi()

const name = ref(props.type?.name ?? '')
const active = ref(props.type?.is_active ?? true)
const nested = ref(false)
const tried = ref(false)
/** کد و جایگاه یک بار حساب می‌شود تا تلاش دوباره همان درخواست باشد */
const place = { code: freeCode(props.types), slot: freeSlot(props.types) }
const save = useSubmit(
  async (key: string) => {
    const row = props.type
    if (row !== undefined) {
      const params = { path: { id: row.id }, header: { 'If-Match': etag(row), 'Idempotency-Key': key } }
      const body = { name: name.value, ...(active.value === row.is_active ? {} : { is_active: active.value }) }
      return (await api.PATCH('/api/v1/ledger/dimension-types/{id}', { params, body })).data
    }
    const { data } = await api.POST('/api/v1/ledger/dimension-types', {
      params: { header: { 'Idempotency-Key': key } },
      body: { ...place, name: name.value, is_hierarchical: nested.value, sort_order: 1000 },
    })
    return data
  },
  (row) => emit('saved', row),
)
function submit(): void {
  tried.value = true
  if (name.value.trim() !== '') void save.submit()
}
</script>

<template>
  <HkModal
    open
    :title="type ? t('accounting.dimensions.editType') : t('accounting.dimensions.addType')"
    size="sm"
    :close-on-scrim="false"
    @update:open="emit('close')"
  >
    <form class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <HkFormField
        :label="t('accounting.dimensions.name')"
        :hint="t('accounting.dimensions.typeHint')"
        :error="tried && name.trim() === '' ? t('common.required') : save.errorAt('/name')"
        required
      >
        <HkInput v-model="name" dir="auto" maxlength="200" autocomplete="off" />
      </HkFormField>
      <HkCheckbox
        v-if="!type"
        v-model="nested"
        :label="t('accounting.dimensions.nested')"
        :hint="t('accounting.dimensions.nestedHint')"
      />
      <HkCheckbox v-else-if="isOwn(type)" v-model="active" :label="t('accounting.dimensions.inUse')" />
      <ProblemNotice
        v-if="save.problem.value"
        :problem="save.problem.value"
        :pointers="['/name']"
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

<script setup lang="ts">
import { useApi } from '@hk/auth'
import { HkAlert, HkCombobox, HkFormField, HkModal } from '@hk/ui'
import { useQuery } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { readAll } from '../../app/queries.ts'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import QueryState from '../../components/QueryState.vue'
import { useSubmit } from '../../composables/submit.ts'
import type { DimensionType, DimensionValue } from './dimensions.ts'

/** یکی کردن مقدار تکراری با اصلی آن. برگشت ندارد، پس نام هر دو گفته می‌شود. */
const props = defineProps<{ type: DimensionType; loser: DimensionValue }>()
const emit = defineEmits<{ close: []; merged: [] }>()
const { t } = useI18n()
const api = useApi()

const winner = ref<string | null>(null)
const tried = ref(false)
/** همهٔ صفحه‌ها خوانده می‌شود؛ مقدار اصلی شاید ردیف دویستم باشد */
const values = useQuery({
  queryKey: ['ledger.dimension-values', props.type.id, 'all'],
  queryFn: ({ signal }) =>
    readAll(async (page) => {
      const params = { path: { type_id: props.type.id }, query: { ...page, is_active: true } }
      return (await api.GET('/api/v1/ledger/dimension-types/{type_id}/values', { params, signal })).data
    }),
})
const options = computed(() =>
  (values.data.value ?? [])
    .filter(
      (item) =>
        item.id !== props.loser.id &&
        item.merged_into_id === null &&
        item.is_group === props.loser.is_group &&
        (item.company_id === null || item.company_id === props.loser.company_id),
    )
    .map((item) => ({ value: item.id, label: item.name, search: item.code })),
)
const merge = useSubmit(
  async (key: string) => {
    const target = (values.data.value ?? []).find((item) => item.id === winner.value)
    if (target === undefined) throw new Error('no winner')
    return api.POST('/api/v1/ledger/dimension-values/{id}/merge', {
      params: { path: { id: props.loser.id }, header: { 'Idempotency-Key': key } },
      body: { winner_id: target.id },
    })
  },
  () => emit('merged'),
)
function submit(): void {
  tried.value = true
  if (winner.value !== null) void merge.submit()
}
</script>

<template>
  <HkModal open :title="t('accounting.merge.title')" :close-on-scrim="false" @update:open="emit('close')">
    <QueryState :query="values">
      <form class="flex flex-col gap-5" novalidate @submit.prevent="submit">
        <p class="text-sm leading-7 text-default">{{ t('accounting.merge.text', { name: loser.name }) }}</p>
        <HkFormField
          :label="t('accounting.merge.winner')"
          :error="tried && winner === null ? t('common.required') : merge.errorAt('/winner_id')"
          required
        >
          <HkCombobox v-model="winner" :options="options" />
        </HkFormField>
        <HkAlert tone="warning" :live="false">{{ t('accounting.merge.forever') }}</HkAlert>
        <ProblemNotice v-if="merge.problem.value" :problem="merge.problem.value" :pointers="['/winner_id']" />
        <FormActions
          :label="t('accounting.merge.action')"
          :pending="merge.pending.value"
          :slow="merge.slow.value"
          cancel
          @cancel="emit('close')"
        />
      </form>
    </QueryState>
  </HkModal>
</template>

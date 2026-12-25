<script setup lang="ts">
import type { components } from '@hk/api-client'
import { useApi } from '@hk/auth'
import { HkFormField, HkModal, HkSelect } from '@hk/ui'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag, readAll, REFERENCE } from '../../app/queries.ts'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import QueryState from '../../components/QueryState.vue'
import { useDraft } from '../../composables/draft.ts'
import { useSubmit } from '../../composables/submit.ts'
import type { AccountNode } from './chart.ts'

type Rule = 'required' | 'optional' | 'forbidden'

/** هنگام ثبت روی این حساب، شخص یا مرکز هزینه یا پروژه پرسیده شود؟ «نه» یعنی قاعده‌ای نوشته نمی‌شود. */
const props = defineProps<{ node: AccountNode }>()
const emit = defineEmits<{ close: []; saved: []; stale: [] }>()
const { t } = useI18n()
const api = useApi()
const queries = useQueryClient()

const path = { id: props.node.id }
const KEY = ['ledger.account', props.node.id, 'rules']
const rules = useQuery({
  queryKey: KEY,
  queryFn: async ({ signal }) =>
    (await api.GET('/api/v1/ledger/accounts/{id}/dimension-rules', { params: { path }, signal })).data,
})
const types = useQuery({
  queryKey: ['ledger.dimension-types'],
  queryFn: ({ signal }) =>
    readAll(async (query) => (await api.GET('/api/v1/ledger/dimension-types', { params: { query }, signal })).data),
  staleTime: REFERENCE,
})
const shown = computed(() =>
  (types.data.value ?? []).filter((type) => type.is_active || rules.data.value?.rules[type.code] !== undefined),
)
const options = computed(() =>
  (['forbidden', 'optional', 'required'] as const).map((value) => ({ value, label: t(`accounting.rules.${value}`) })),
)
const draft = useDraft<components['schemas']['AccountDimensionRulesOut'], Record<string, Rule>>(
  () => (types.data.value === undefined ? undefined : rules.data.value),
  {},
  (row) => Object.fromEntries(shown.value.map(({ code }) => [code, row.rules[code] ?? 'forbidden'])),
)
const save = useSubmit(
  async (key: string) => {
    const base = draft.base.value
    if (base === undefined) throw new Error('the rules are not loaded')
    // «ممنوع» که از پیش نوشته نشده همان نبود قاعده است و نوشته نمی‌شود
    const wanted = Object.entries(draft.form.value).filter(
      ([code, rule]) => rule !== 'forbidden' || base.rules[code] === 'forbidden',
    )
    return api.PUT('/api/v1/ledger/accounts/{id}/dimension-rules', {
      params: { path, header: { 'If-Match': etag(base), 'Idempotency-Key': key } },
      body: { rules: Object.fromEntries(wanted) },
    })
  },
  ({ data }) => {
    draft.take(data)
    queries.setQueryData(KEY, data)
    emit('saved')
  },
)
const isLocked = (code: string): boolean => rules.data.value?.locked.includes(code) ?? false
</script>

<template>
  <HkModal open :title="t('accounting.rules.title')" :close-on-scrim="false" @update:open="emit('close')">
    <QueryState :query="[rules, types]">
      <form class="flex flex-col gap-5" novalidate @submit.prevent="draft.dirty.value && save.submit()">
        <p class="text-sm leading-7 text-secondary">{{ t('accounting.rules.text') }}</p>
        <div class="grid gap-4 sm:grid-cols-2">
          <HkFormField
            v-for="type in shown"
            :key="type.code"
            :label="type.name"
            :hint="isLocked(type.code) ? t('accounting.rules.locked') : undefined"
            :error="save.errorAt(`/rules/${type.code}`)"
          >
            <HkSelect
              :model-value="draft.form.value[type.code] ?? 'forbidden'"
              :options="options"
              :disabled="isLocked(type.code)"
              @update:model-value="(rule: Rule) => (draft.form.value = { ...draft.form.value, [type.code]: rule })"
            />
          </HkFormField>
        </div>
        <ProblemNotice
          v-if="save.problem.value"
          :problem="save.problem.value"
          :pointers="shown.map((type) => `/rules/${type.code}`)"
          @retry="emit('stale')"
        />
        <FormActions
          :label="t('common.actions.save')"
          :pending="save.pending.value"
          :slow="save.slow.value"
          :disabled="!draft.dirty.value"
          cancel
          @cancel="emit('close')"
        />
      </form>
    </QueryState>
  </HkModal>
</template>

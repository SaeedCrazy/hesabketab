<script setup lang="ts">
import type { components } from '@hk/api-client'
import { useApi, useCompany } from '@hk/auth'
import { HkBadge, HkModal } from '@hk/ui'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { readAll, REFERENCE } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import QueryState from '../../components/QueryState.vue'
import { useSubmit } from '../../composables/submit.ts'
import TemplateProblem from './TemplateProblem.vue'

type Template = components['schemas']['CoaTemplateOut']

/** حساب‌های ویژهٔ صنف (کافه، پوشاک، برق) که روی کدینگ عمومی می‌آید و حساب‌های موجود را عوض نمی‌کند */
const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{ done: [] }>()
const { t } = useI18n()
const api = useApi()
const company = useCompany()
const queries = useQueryClient()
const id = company.current?.id

const templates = useQuery({
  queryKey: ['ledger.coa-templates'],
  queryFn: ({ signal }) =>
    readAll(async (query) => (await api.GET('/api/v1/ledger/coa-templates', { params: { query }, signal })).data),
  staleTime: REFERENCE,
  enabled: open,
})
const config = useQuery({
  queryKey: ['ledger.config', id],
  queryFn: async ({ signal }) => {
    if (id === undefined) throw new Error('no company')
    return (await api.GET('/api/v1/ledger/companies/{id}/config', { params: { path: { id } }, signal })).data
  },
  enabled: open,
})
const offered = computed(() =>
  (templates.data.value ?? []).filter(
    (template) => template.extends_code !== null && template.extends_code === config.data.value?.coa_template_code,
  ),
)
const isApplied = (template: Template): boolean =>
  config.data.value?.extensions.some((applied) => applied.template_code === template.code) ?? false

const busy = ref<string | null>(null)
const apply = useSubmit(
  async (key: string, template: Template) => {
    if (id === undefined) throw new Error('no company')
    busy.value = template.code
    return api.POST('/api/v1/ledger/companies/{id}/coa/apply-extension', {
      params: { path: { id }, header: { 'Idempotency-Key': key } },
      body: { code: template.code, version: template.version },
    })
  },
  async () => {
    await queries.invalidateQueries({ queryKey: ['ledger.config', id] })
    emit('done')
  },
)
</script>

<template>
  <HkModal v-model:open="open" :title="t('accounting.chart.extensions')">
    <p class="mb-4 text-sm leading-7 text-secondary">{{ t('accounting.extensions.text') }}</p>
    <QueryState :query="[templates, config]">
      <ul class="flex flex-col divide-y divide-subtle">
        <li v-for="template in offered" :key="template.code" class="flex flex-wrap items-center gap-3 py-3">
          <div class="min-w-0 flex-1">
            <p class="text-sm font-medium text-default">{{ template.name_fa }}</p>
            <HkBadge v-if="template.confidence === 'low'" tone="warning" class="mt-1">
              {{ t('accounting.setup.sample') }}
            </HkBadge>
          </div>
          <HkBadge v-if="isApplied(template)" tone="success">{{ t('accounting.extensions.applied') }}</HkBadge>
          <ActionButton
            v-else
            permission="ledger.coa.setup"
            variant="ghost"
            :loading="apply.pending.value && busy === template.code"
            :disabled="apply.pending.value"
            @click="apply.submit(template)"
          >
            {{ t('accounting.extensions.apply') }}
          </ActionButton>
        </li>
      </ul>
      <p v-if="offered.length === 0" class="text-sm text-muted">{{ t('accounting.extensions.none') }}</p>
    </QueryState>
    <TemplateProblem class="mt-4" :problem="apply.problem.value" />
  </HkModal>
</template>

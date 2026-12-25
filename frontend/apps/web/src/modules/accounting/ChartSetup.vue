<script setup lang="ts">
import type { components } from '@hk/api-client'
import { useApi, useCompany, useSession, type Company } from '@hk/auth'
import { HkAlert, HkBadge, HkCard, HkFormField, HkSelect } from '@hk/ui'
import { useQuery } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { readAll, REFERENCE } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import QueryState from '../../components/QueryState.vue'
import { useSubmit } from '../../composables/submit.ts'
import TemplateProblem from './TemplateProblem.vue'

type Template = components['schemas']['CoaTemplateOut']

/** نخستین کدینگ شرکت: از یک قالب آماده، یا رونوشت از شرکت دیگر همین کسب‌وکار. */
const emit = defineEmits<{ done: [] }>()
const { t } = useI18n()
const api = useApi()
const company = useCompany()
const session = useSession()

const templates = useQuery({
  queryKey: ['ledger.coa-templates'],
  queryFn: ({ signal }) =>
    readAll(async (query) => (await api.GET('/api/v1/ledger/coa-templates', { params: { query }, signal })).data),
  staleTime: REFERENCE,
})
const bases = computed(() => (templates.data.value ?? []).filter((template) => template.extends_code === null))
const others = computed(() => company.companies.filter((item) => item.id !== company.current?.id))
const source = ref('')
const sources = computed(() => [
  { value: '', label: t('accounting.setup.chooseCompany') },
  ...others.value.map((item) => ({ value: item.id, label: item.name })),
])

function here(): Company['id'] {
  if (company.current === null) throw new Error('no company')
  return company.current.id
}
const apply = useSubmit(
  async (key: string, template: Template) =>
    api.POST('/api/v1/ledger/companies/{id}/coa/apply-template', {
      params: { path: { id: here() }, header: { 'Idempotency-Key': key } },
      body: { code: template.code, version: template.version, replace_unused: false },
    }),
  () => emit('done'),
)
const copy = useSubmit(
  async (key: string) => {
    const from = others.value.find((item) => item.id === source.value)
    if (from === undefined) throw new Error('no source')
    return api.POST('/api/v1/ledger/companies/{id}/coa/copy-from/{source_company_id}', {
      params: { path: { id: here(), source_company_id: from.id }, header: { 'Idempotency-Key': key } },
      body: { replace_unused: false },
    })
  },
  () => emit('done'),
)
</script>

<template>
  <div class="flex flex-col gap-6">
    <p class="text-sm leading-7 text-secondary">{{ t('accounting.setup.text') }}</p>
    <HkAlert v-if="!session.access.can('ledger.coa.setup')">{{ t('accounting.setup.noPermission') }}</HkAlert>
    <QueryState :query="templates">
      <HkCard v-for="template in bases" :key="template.code" :title="template.name_fa">
        <template v-if="template.confidence === 'low'" #actions>
          <HkBadge tone="warning">{{ t('accounting.setup.sample') }}</HkBadge>
        </template>
        <p class="text-sm leading-7 text-default">{{ t('accounting.setup.templateText') }}</p>
        <p v-if="template.confidence === 'low'" class="mt-1 text-xs leading-6 text-muted">
          {{ t('accounting.setup.sampleText') }}
        </p>
        <template #footer>
          <ActionButton
            permission="ledger.coa.setup"
            :loading="apply.pending.value"
            :disabled="copy.pending.value"
            @click="apply.submit(template)"
          >
            {{ t('accounting.setup.apply') }}
          </ActionButton>
        </template>
      </HkCard>
    </QueryState>
    <TemplateProblem :problem="apply.problem.value" />
    <HkCard
      v-if="others.length > 0 && session.access.can('ledger.coa.setup')"
      :title="t('accounting.setup.copy')"
      :subtitle="t('accounting.setup.copyText')"
    >
      <form class="flex flex-wrap items-end gap-3" @submit.prevent="source !== '' && copy.submit()">
        <HkFormField :label="t('accounting.setup.from')" class="min-w-[min(14rem,100%)] flex-1">
          <HkSelect v-model="source" :options="sources" />
        </HkFormField>
        <ActionButton
          type="submit"
          variant="ghost"
          permission="ledger.coa.setup"
          :loading="copy.pending.value"
          :disabled="source === '' || apply.pending.value"
        >
          {{ t('accounting.setup.copyAction') }}
        </ActionButton>
      </form>
      <TemplateProblem class="mt-4" :problem="copy.problem.value" />
    </HkCard>
  </div>
</template>

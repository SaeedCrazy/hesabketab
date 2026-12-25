<script setup lang="ts">
import { useApi, useCompany } from '@hk/auth'
import { HkBadge, HkDataTable, HkEmptyState } from '@hk/ui'
import { CalendarRange, Plus } from '@lucide/vue'
import { useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { at, usePages } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import PageIntro from '../../components/PageIntro.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import { YEAR_TONE, type Year } from './fiscal.ts'
import YearDialog from './YearDialog.vue'

const { t } = useI18n()
const { date } = useFormat()
const api = useApi()
const company = useCompany()
const queries = useQueryClient()
const router = useRouter()
const id = company.current?.id

const years = usePages({
  key: ['ledger.fiscal-years', id],
  read: async (cursor, signal) => {
    if (id === undefined) throw new Error('no company')
    const query = { limit: 50, sort: '-start_date', ...at(cursor) }
    return (await api.GET('/api/v1/ledger/companies/{id}/fiscal-years', { params: { path: { id }, query }, signal }))
      .data
  },
})
const columns = computed(() => [
  { key: 'name', label: t('accounting.years.name'), rowHeader: true },
  { key: 'dates', label: t('accounting.years.dates') },
  { key: 'status', label: t('accounting.years.status') },
])
const creating = ref(false)
async function created(year: Year): Promise<void> {
  creating.value = false
  await queries.invalidateQueries({ queryKey: ['ledger.fiscal-years', id] })
  await queries.invalidateQueries({ queryKey: ['core.onboarding'] })
  await router.push(`/settings/accounting/fiscal-years/${year.id}`)
}
</script>

<template>
  <div class="flex max-w-4xl flex-col gap-6">
    <PageIntro :text="t('accounting.years.text')">
      <ActionButton permission="ledger.fiscal.manage" :disabled="years.isPending.value" @click="creating = true">
        <Plus class="size-4" aria-hidden="true" />{{ t('accounting.years.create') }}
      </ActionButton>
    </PageIntro>
    <QueryState :query="years" own-loading>
      <HkDataTable
        :columns="columns"
        :rows="years.rows.value"
        :row-key="(row) => row.id"
        :caption="t('accounting.years.title')"
        :loading="years.isPending.value"
        :has-more="years.hasMore.value"
        :loading-more="years.loadingMore.value"
        @more="years.more()"
      >
        <template #cell-name="{ row }">
          <RouterLink
            :to="`/settings/accounting/fiscal-years/${row.id}`"
            class="font-medium text-brand underline underline-offset-4"
          >
            {{ row.name }}
          </RouterLink>
        </template>
        <template #cell-dates="{ row }">
          <span class="num">{{
            t('accounting.years.range', { from: date(row.start_date), to: date(row.end_date) })
          }}</span>
        </template>
        <template #cell-status="{ row }">
          <HkBadge :tone="YEAR_TONE[row.status]">{{ t(`accounting.years.state.${row.status}`) }}</HkBadge>
        </template>
        <template #empty>
          <HkEmptyState
            :icon="CalendarRange"
            :title="t('accounting.years.empty')"
            :text="t('accounting.years.emptyText')"
          />
        </template>
      </HkDataTable>
    </QueryState>
    <YearDialog v-if="creating" :years="years.rows.value" @close="creating = false" @saved="created" />
  </div>
</template>

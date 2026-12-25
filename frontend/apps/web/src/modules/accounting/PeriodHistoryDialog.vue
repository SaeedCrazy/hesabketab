<script setup lang="ts">
import { useApi } from '@hk/auth'
import { HkDataTable, HkModal } from '@hk/ui'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { at, usePages } from '../../app/queries.ts'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import type { Period } from './fiscal.ts'

const props = defineProps<{ period: Period }>()
const emit = defineEmits<{ close: [] }>()
const { t } = useI18n()
const { dateTime } = useFormat()
const api = useApi()
const events = usePages({
  key: ['ledger.period-history', props.period.id],
  read: async (cursor, signal) => {
    const params = { path: { id: props.period.id }, query: { limit: 20, ...at(cursor) } }
    return (await api.GET('/api/v1/ledger/fiscal-periods/{id}/history', { params, signal })).data
  },
})
const columns = computed(() => [
  { key: 'occurred_at', label: t('profile.events.time') },
  { key: 'change', label: t('accounting.history.change'), rowHeader: true },
  { key: 'reason', label: t('accounting.period.reason') },
])
</script>

<template>
  <HkModal open :title="t('accounting.history.title', { period: period.name })" size="lg" @update:open="emit('close')">
    <QueryState :query="events" own-loading>
      <HkDataTable
        :columns="columns"
        :rows="events.rows.value"
        :row-key="(row) => row.occurred_at"
        :caption="t('accounting.history.title', { period: period.name })"
        :loading="events.isPending.value"
        :has-more="events.hasMore.value"
        :loading-more="events.loadingMore.value"
        @more="events.more()"
      >
        <template #cell-occurred_at="{ row }">
          <span class="num whitespace-nowrap">{{ dateTime(row.occurred_at) }}</span>
        </template>
        <template #cell-change="{ row }">
          {{
            t('accounting.history.step', {
              from: t(`accounting.period.state.${row.from_status}`),
              to: t(`accounting.period.state.${row.to_status}`),
            })
          }}
        </template>
        <template #empty>
          <p class="p-6 text-center text-sm text-muted">{{ t('accounting.history.empty') }}</p>
        </template>
      </HkDataTable>
    </QueryState>
  </HkModal>
</template>

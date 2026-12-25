<script setup lang="ts" generic="T">
import { useI18n } from 'vue-i18n'
import HkButton from './HkButton.vue'
import HkLoadingState from './HkLoadingState.vue'
import HkTable, { type HkColumn } from './HkTable.vue'

/**
 * جدول فهرست‌های API با صفحه‌بندی مکان‌نما: ردیف‌های تازه زیر ردیف‌های پیشین می‌آیند و جای کاربر گم نمی‌شود. مرتب‌سازی و فیلتر
 * کار سرور است. دکمهٔ «بیشتر» پس از بارگذاری سر جایش می‌ماند تا فوکوس صفحه‌کلید نپرد.
 */
defineProps<{
  columns: readonly HkColumn[]
  rows: readonly T[]
  rowKey: (row: T) => string | number
  caption: string
  loading?: boolean
  hasMore?: boolean
  loadingMore?: boolean
}>()
const emit = defineEmits<{ more: [] }>()
defineSlots<
  {
    [K in `cell-${string}`]?: (props: { row: T }) => unknown
  } & { empty?: () => unknown }
>()

const { t } = useI18n()
const valueOf = (row: T, key: string): unknown => (row as Record<string, unknown>)[key]
</script>

<template>
  <div class="flex flex-col gap-4">
    <HkTable :columns="columns" :rows="rows" :row-key="rowKey" :caption="caption" :loading="loading">
      <template v-for="column in columns" :key="column.key" #[`cell-${column.key}`]="{ row }">
        <slot :name="`cell-${column.key}`" :row="row">{{ valueOf(row, column.key) }}</slot>
      </template>
      <template #empty><slot name="empty" /></template>
    </HkTable>
    <HkLoadingState v-if="loading && rows.length === 0" :label="t('ui.table.loading')" />
    <HkButton v-if="hasMore" variant="ghost" class="self-center" :loading="loadingMore" @click="emit('more')">
      {{ t('ui.table.more') }}
    </HkButton>
  </div>
</template>

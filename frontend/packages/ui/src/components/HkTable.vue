<script setup lang="ts" generic="T">
/**
 * جدول معنایی سبک (`<table>`، `<caption>`، `scope="col"`): ستون عددی با `text-end` و ارقام جدولی؛ حالت بارگذاری
 * با `aria-busy`. جدولی که از صفحه پهن‌تر است خودش افقی می‌پیماید و با صفحه‌کلید هم فوکوس می‌گیرد.
 */
export interface HkColumn {
  key: string
  label: string
  align?: 'start' | 'end' | 'center'
  numeric?: boolean
  /** ستون سرسطر (`<th scope="row">`) */
  rowHeader?: boolean
  /** ستون کم‌اهمیت‌تر که روی گوشی پنهان است */
  wideOnly?: boolean
}

withDefaults(
  defineProps<{
    columns: readonly HkColumn[]
    rows: readonly T[]
    rowKey: (row: T) => string | number
    caption: string
    captionHidden?: boolean
    loading?: boolean
  }>(),
  { captionHidden: true, loading: false },
)

defineSlots<
  {
    [K in `cell-${string}`]?: (props: { row: T }) => unknown
  } & {
    empty?: () => unknown
    footer?: () => unknown
  }
>()

const alignClass = (c: HkColumn) => [
  c.numeric || c.align === 'end' ? 'text-end' : c.align === 'center' ? 'text-center' : 'text-start',
  c.wideOnly ? 'hidden md:table-cell' : '',
]
const cellText = (row: T, key: string): string => {
  const value = (row as Record<string, unknown>)[key]
  return typeof value === 'string' || typeof value === 'number' ? String(value) : ''
}
</script>

<template>
  <div
    class="relative overflow-x-auto rounded-xl border border-subtle"
    :aria-busy="loading || undefined"
    role="region"
    :aria-label="caption"
    tabindex="0"
  >
    <table class="w-full border-collapse text-sm">
      <caption :class="captionHidden ? 'sr-only' : 'px-4 py-3 text-start text-sm text-secondary'">
        {{
          caption
        }}
      </caption>
      <thead class="bg-sunken">
        <tr>
          <th
            v-for="column in columns"
            :key="column.key"
            scope="col"
            class="whitespace-nowrap px-4 py-3 text-xs font-medium text-secondary"
            :class="alignClass(column)"
          >
            {{ column.label }}
          </th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="rowKey(row)" class="border-t border-subtle hover:bg-hover">
          <component
            :is="column.rowHeader ? 'th' : 'td'"
            v-for="column in columns"
            :key="column.key"
            :scope="column.rowHeader ? 'row' : undefined"
            class="px-4 py-3 text-default"
            :class="[
              alignClass(column),
              column.numeric ? 'num whitespace-nowrap' : '',
              column.rowHeader ? 'font-normal' : '',
            ]"
          >
            <slot :name="`cell-${column.key}`" :row="row">{{ cellText(row, column.key) }}</slot>
          </component>
        </tr>
      </tbody>
      <tfoot v-if="$slots.footer" class="border-t-2 border-field bg-sunken font-bold">
        <slot name="footer" />
      </tfoot>
    </table>
    <slot v-if="rows.length === 0 && !loading" name="empty" />
  </div>
</template>

<script setup lang="ts">
import type { components } from '@hk/api-client'
import { faSearchKey } from '@hk/text'
import { HkBadge, HkCheckbox, HkFormField, HkInput } from '@hk/ui'
import { ChevronDown } from '@lucide/vue'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useFormat } from '../../composables/format.ts'
import { useNames } from '../../composables/names.ts'

type Permission = components['schemas']['PermissionOut']

/** مجوزهای یک نقش، دسته‌بندی‌شده با بخش‌های برنامه. مجوز مهم نشان دارد تا کسی بی‌خبر آن را ندهد. */
const chosen = defineModel<Record<string, boolean>>({ required: true })
const props = defineProps<{ permissions: readonly Permission[]; disabled?: boolean }>()

const { t } = useI18n()
const { digits } = useFormat()
const names = useNames()

const search = ref('')
const opened = ref<Record<string, boolean>>({})
/** متن و کلید جست‌وجو یک بار ساخته می‌شود، نه با هر حرف */
const named = computed(() =>
  props.permissions.map((item) => {
    const name = names.permission(item.code)
    return { ...item, name, key: faSearchKey(name) }
  }),
)
const groups = computed(() => {
  const wanted = faSearchKey(search.value)
  const found = new Map<string, (typeof named.value)[number][]>()
  for (const item of named.value) {
    if (!item.key.includes(wanted)) continue
    const items = found.get(item.module)
    if (items === undefined) found.set(item.module, [item])
    else items.push(item)
  }
  return Array.from(found, ([module, items]) => ({ module, name: names.module(module), items }))
})
const countOf = (items: readonly Permission[]): number => items.filter(({ code }) => chosen.value[code] === true).length
/** نتیجهٔ جست‌وجو خودش باز می‌شود، مگر آن‌قدر بلند باشد که نه خواندنی است و نه گوشی ضعیف آن را زود می‌کشد */
const SHORT = 50
const found = computed(() => groups.value.reduce((total, { items }) => total + items.length, 0))
const isOpen = (module: string): boolean => opened.value[module] ?? (search.value.trim() !== '' && found.value <= SHORT)
watch(search, () => (opened.value = {})) // هر جست‌وجو از نو باز و بسته می‌شود
function set(code: string, on: boolean): void {
  chosen.value = { ...chosen.value, [code]: on }
}
</script>

<template>
  <div class="flex flex-col gap-4">
    <HkFormField :label="t('settings.role.search')">
      <HkInput v-model="search" type="search" dir="auto" autocomplete="off" />
    </HkFormField>
    <p v-if="groups.length === 0" class="text-sm text-muted" role="status">{{ t('settings.role.nothing') }}</p>
    <div class="flex flex-col divide-y divide-subtle rounded-xl border border-subtle">
      <section v-for="group in groups" :key="group.module">
        <h3>
          <button
            type="button"
            class="flex min-h-12 w-full items-center gap-3 px-4 text-start text-sm font-medium text-default hover:bg-hover"
            :aria-expanded="isOpen(group.module)"
            @click="opened[group.module] = !isOpen(group.module)"
          >
            <ChevronDown class="size-4 shrink-0" :class="isOpen(group.module) ? 'rotate-180' : ''" aria-hidden="true" />
            <span class="flex-1">{{ group.name }}</span>
            <span class="num text-xs font-normal text-muted">
              {{
                t('settings.role.chosen', { count: digits(countOf(group.items)), total: digits(group.items.length) })
              }}
            </span>
          </button>
        </h3>
        <ul v-if="isOpen(group.module)" class="px-4 pb-3 sm:columns-2">
          <li v-for="item in group.items" :key="item.code" class="flex break-inside-avoid items-start gap-2">
            <HkCheckbox
              class="flex-1"
              :model-value="chosen[item.code] === true"
              :label="item.name"
              :disabled="disabled"
              @update:model-value="(on: boolean) => set(item.code, on)"
            />
            <HkBadge v-if="item.risk === 'critical'" tone="warning" class="mt-2 shrink-0">
              {{ t('settings.role.critical') }}
            </HkBadge>
          </li>
        </ul>
      </section>
    </div>
  </div>
</template>

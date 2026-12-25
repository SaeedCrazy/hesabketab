<script setup lang="ts">
import { HkBadge } from '@hk/ui'
import { ChevronDown } from '@lucide/vue'
import { useI18n } from 'vue-i18n'
import { useFormat } from '../../composables/format.ts'
import type { AccountNode, Branch } from './chart.ts'

/** یک سطح از درخت حساب‌ها؛ هر گروه با دکمهٔ خودش باز و بسته می‌شود (فهرست تودرتو، نه tree که صفحه‌کلید ویژه می‌خواهد). */
defineProps<{ branches: readonly Branch[]; isOpen: (id: string) => boolean }>()
const emit = defineEmits<{ toggle: [id: string]; pick: [account: AccountNode] }>()
const { t } = useI18n()
const { digits } = useFormat()
</script>

<template>
  <ul>
    <li v-for="{ account, children } in branches" :key="account.id">
      <div class="flex min-h-11 items-center gap-1 rounded-lg hover:bg-hover">
        <button
          v-if="children.length > 0"
          type="button"
          class="grid size-10 shrink-0 place-items-center rounded-lg text-secondary"
          :aria-expanded="isOpen(account.id)"
          :aria-label="t('accounting.chart.children', { name: account.name })"
          @click="emit('toggle', account.id)"
        >
          <ChevronDown
            class="size-4"
            :class="isOpen(account.id) ? '' : 'rotate-90 ltr:-rotate-90'"
            aria-hidden="true"
          />
        </button>
        <span v-else class="size-10 shrink-0" aria-hidden="true" />
        <button
          type="button"
          class="flex min-h-10 min-w-0 flex-1 items-center gap-3 text-start text-sm"
          :class="account.kind === 'group' ? 'font-medium text-strong' : 'text-default'"
          @click="emit('pick', account)"
        >
          <bdi dir="ltr" class="num shrink-0 text-xs text-muted">{{ digits(account.code) }}</bdi>
          <span class="min-w-0 break-words">{{ account.name }}</span>
          <HkBadge v-if="!account.is_active" tone="warning">{{ t('common.inactive') }}</HkBadge>
        </button>
      </div>
      <AccountBranch
        v-if="children.length > 0 && isOpen(account.id)"
        class="ms-5 border-s border-subtle ps-1"
        :branches="children"
        :is-open="isOpen"
        @toggle="(id: string) => emit('toggle', id)"
        @pick="(picked: AccountNode) => emit('pick', picked)"
      />
    </li>
  </ul>
</template>

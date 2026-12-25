<script setup lang="ts">
import { useApi } from '@hk/auth'
import { Bell } from '@lucide/vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useLive } from '../app/live.ts'
import { useFormat } from '../composables/format.ts'

/** زنگ اعلان. خبر تازه از جریان زنده می‌رسد؛ خود پیام داده‌ای ندارد و شمار از API خوانده می‌شود. */
const { t } = useI18n()
const { digits } = useFormat()
const api = useApi()
useLive({ topics: ['notification', 'jobs'], queries: useQueryClient() })

const MOST = 99
const unread = useQuery({
  queryKey: ['core.notifications', 'unread'],
  queryFn: async ({ signal }) => {
    const query = { read_at__isnull: true, include_total: true, limit: 1 }
    const { data } = await api.GET('/api/v1/core/notifications', { params: { query }, signal })
    return data.page.total?.value ?? data.data.length
  },
})
const count = computed(() => unread.data.value ?? 0)
const shown = computed(() => (count.value > MOST ? `${digits(MOST)}+` : digits(count.value)))
</script>

<template>
  <RouterLink
    to="/notifications"
    class="relative grid size-10 place-items-center rounded-xl border border-subtle text-secondary hover:bg-hover"
    :aria-label="count > 0 ? t('shell.bell.unread', { count: shown }) : t('shell.bell.none')"
    data-testid="bell"
  >
    <Bell class="size-4" aria-hidden="true" />
    <span
      v-if="count > 0"
      class="num absolute -top-1.5 -end-1.5 grid min-w-5 place-items-center rounded-full bg-brand px-1 text-xs font-bold text-on-brand"
      aria-hidden="true"
      >{{ shown }}</span
    >
  </RouterLink>
</template>

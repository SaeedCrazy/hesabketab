<script setup lang="ts">
import { useApi } from '@hk/auth'
import { HkBadge, HkButton, HkCard, HkEmptyState, HkSegmented } from '@hk/ui'
import { BellOff } from '@lucide/vue'
import { useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { at, usePages } from '../../app/queries.ts'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import { useProblemToast } from '../../composables/problems.ts'
import { useNames } from '../../composables/names.ts'
import { useSubmit } from '../../composables/submit.ts'

const { t } = useI18n()
const names = useNames()
const { dateTime } = useFormat()
const api = useApi()
const queries = useQueryClient()
const complain = useProblemToast()

const show = ref<'all' | 'unread'>('all')
const shows = computed(() => [
  { value: 'all' as const, label: t('profile.inbox.all') },
  { value: 'unread' as const, label: t('profile.inbox.unread') },
])
const list = usePages({
  key: computed(() => ['core.notifications', 'list', show.value]),
  read: async (cursor, signal) => {
    const query = { limit: 30, ...at(cursor), ...(show.value === 'unread' ? { read_at__isnull: true } : {}) }
    return (await api.GET('/api/v1/core/notifications', { params: { query }, signal })).data
  },
})
const hasUnread = computed(() => list.rows.value.some((item) => item.read_at === null))

type Mark = { all: true } | { all: false; ids: (typeof list.rows.value)[number]['id'][] }
const mark = useSubmit(
  async (key: string, body: Mark) =>
    api.POST('/api/v1/core/notifications/read', { params: { header: { 'Idempotency-Key': key } }, body }),
  () => queries.invalidateQueries({ queryKey: ['core.notifications'] }),
)
async function read(body: Mark): Promise<void> {
  if (!(await mark.submit(body)) && mark.problem.value !== null) complain(mark.problem.value)
}
</script>

<template>
  <div class="flex max-w-3xl flex-col gap-6">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <HkSegmented v-model="show" :options="shows" :label="t('profile.inbox.show')" />
      <div class="flex gap-2">
        <HkButton v-if="hasUnread" variant="ghost" :loading="mark.pending.value" @click="read({ all: true })">
          {{ t('profile.inbox.readAll') }}
        </HkButton>
        <RouterLink to="/profile/notifications" class="btn-ghost">{{ t('profile.inbox.preferences') }}</RouterLink>
      </div>
    </div>
    <HkCard :padded="false">
      <QueryState :query="list">
        <HkEmptyState
          v-if="list.rows.value.length === 0"
          :icon="BellOff"
          :title="t('profile.inbox.empty')"
          :text="t('profile.inbox.emptyText')"
        />
        <ul v-else class="divide-y divide-subtle">
          <li
            v-for="item in list.rows.value"
            :key="item.id"
            class="flex flex-col gap-2 px-5 py-4 sm:flex-row sm:items-start"
          >
            <div class="min-w-0 flex-1">
              <p class="flex flex-wrap items-center gap-2 text-sm font-bold text-strong">
                <span>{{ item.title ?? item.body }}</span>
                <HkBadge v-if="item.read_at === null" tone="brand">{{ t('profile.inbox.new') }}</HkBadge>
              </p>
              <p v-if="item.title" class="text-sm leading-7 text-default">{{ item.body }}</p>
              <p class="text-xs text-muted">
                {{ names.category(item.category) }} ·
                <span class="num">{{ dateTime(item.created_at) }}</span>
              </p>
            </div>
            <HkButton
              v-if="item.read_at === null"
              variant="ghost"
              class="self-start"
              :disabled="mark.pending.value"
              @click="read({ all: false, ids: [item.id] })"
            >
              {{ t('profile.inbox.read') }}
            </HkButton>
          </li>
        </ul>
        <div v-if="list.hasMore.value" class="flex justify-center border-t border-subtle p-4">
          <HkButton variant="ghost" :loading="list.loadingMore.value" @click="list.more()">
            {{ t('ui.table.more') }}
          </HkButton>
        </div>
      </QueryState>
    </HkCard>
  </div>
</template>

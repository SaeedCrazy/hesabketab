<script setup lang="ts">
import type { Uuid } from '@hk/api-client'
import { useApi, useSession } from '@hk/auth'
import { HkBadge, HkButton, HkCard, HkDataTable } from '@hk/ui'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { at, usePages } from '../../app/queries.ts'
import ConfirmDialog from '../../components/ConfirmDialog.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import { useTextOr } from '../../composables/maybe-text.ts'
import { deviceOf } from './device.ts'
import ProfileTabs from './ProfileTabs.vue'

const { t } = useI18n()
const textOr = useTextOr()
const { dateTime } = useFormat()
const api = useApi()
const session = useSession()
const leave = (): void => location.assign('/login')

const sessions = usePages({
  key: ['me.sessions'],
  read: async (cursor, signal) =>
    (await api.GET('/api/v1/me/sessions', { params: { query: at(cursor) }, signal })).data,
})
const events = usePages({
  key: ['me.security-events'],
  read: async (cursor, signal) =>
    (await api.GET('/api/v1/me/security-events', { params: { query: { limit: 20, ...at(cursor) } }, signal })).data,
})

const leaving = ref(false)
const closing = ref<Uuid | null>(null)
async function close() {
  if (closing.value === null) throw new Error('no session')
  return api.DELETE('/api/v1/me/sessions/{id}', { params: { path: { id: closing.value } } })
}
const confirming = computed({
  get: () => closing.value !== null,
  set: (open) => {
    if (!open) closing.value = null
  },
})
const columns = computed(() => [
  { key: 'event', label: t('profile.events.event'), rowHeader: true },
  { key: 'occurred_at', label: t('profile.events.time') },
  { key: 'device', label: t('profile.events.device'), wideOnly: true },
  { key: 'ip', label: t('profile.events.ip'), wideOnly: true },
])

function device(agent: string | null): string {
  const found = deviceOf(agent)
  return found === null ? t('profile.sessions.unknown') : t('profile.sessions.device', { ...found })
}
</script>

<template>
  <div class="flex max-w-4xl flex-col gap-6">
    <ProfileTabs />
    <HkCard :title="t('profile.sessions.card')" :subtitle="t('profile.sessions.text')">
      <template #actions>
        <HkButton variant="ghost" @click="leaving = true">{{ t('profile.sessions.all') }}</HkButton>
      </template>
      <QueryState :query="sessions">
        <ul class="flex flex-col divide-y divide-subtle">
          <li v-for="item in sessions.rows.value" :key="item.id" class="flex flex-wrap items-center gap-3 py-3">
            <div class="min-w-0 flex-1">
              <p class="text-sm font-medium text-default">
                {{ device(item.user_agent) }}
                <HkBadge v-if="item.current" tone="success" class="ms-2">{{ t('profile.sessions.current') }}</HkBadge>
              </p>
              <p class="text-xs leading-6 text-muted">
                {{ t('profile.sessions.seen', { time: dateTime(item.last_seen_at) }) }}
                <bdi v-if="item.ip" dir="ltr" class="ms-2">{{ item.ip }}</bdi>
              </p>
            </div>
            <HkButton v-if="!item.current" variant="ghost" @click="closing = item.id">
              {{ t('profile.sessions.close') }}
            </HkButton>
          </li>
        </ul>
        <HkButton
          v-if="sessions.hasMore.value"
          variant="ghost"
          :loading="sessions.loadingMore.value"
          @click="sessions.more()"
        >
          {{ t('ui.table.more') }}
        </HkButton>
      </QueryState>
    </HkCard>
    <HkCard :title="t('profile.events.title')" :subtitle="t('profile.events.text')">
      <QueryState :query="events" own-loading>
        <HkDataTable
          :columns="columns"
          :rows="events.rows.value"
          :row-key="(row) => row.id"
          :caption="t('profile.events.title')"
          :loading="events.isPending.value"
          :has-more="events.hasMore.value"
          :loading-more="events.loadingMore.value"
          @more="events.more()"
        >
          <template #cell-event="{ row }">
            {{ textOr(`profile.events.kind.${row.event}`, row.event) }}
          </template>
          <template #cell-occurred_at="{ row }">
            <span class="num whitespace-nowrap">{{ dateTime(row.occurred_at) }}</span>
          </template>
          <template #cell-device="{ row }">{{ device(row.user_agent) }}</template>
          <template #cell-ip="{ row }">
            <bdi dir="ltr">{{ row.ip }}</bdi>
          </template>
        </HkDataTable>
      </QueryState>
    </HkCard>
    <ConfirmDialog
      v-model:open="confirming"
      :title="t('profile.sessions.close')"
      :text="t('profile.sessions.closeText')"
      :action="t('profile.sessions.close')"
      :run="close"
      @done="sessions.refetch()"
    />
    <ConfirmDialog
      v-model:open="leaving"
      :title="t('profile.sessions.all')"
      :text="t('profile.sessions.allText')"
      :action="t('profile.sessions.all')"
      danger
      :run="() => session.signOut(true)"
      @done="leave"
    />
  </div>
</template>

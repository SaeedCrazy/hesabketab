<script setup lang="ts">
import { useApi } from '@hk/auth'
import { HkBadge, HkDataTable, HkEmptyState, HkSegmented } from '@hk/ui'
import { UserPlus, Users } from '@lucide/vue'
import { useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { at, usePages } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import PageIntro from '../../components/PageIntro.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import InviteDialog from './InviteDialog.vue'
import { STATUS_TONE, type Member } from './members.ts'

type Status = Member['status']
const STATUSES: readonly Status[] = ['active', 'invited', 'suspended', 'removed']

const { t } = useI18n()
const { dateTime, digits } = useFormat()
const api = useApi()
const queries = useQueryClient()

const status = ref<Status>('active')
const statuses = computed(() => STATUSES.map((value) => ({ value, label: t(`settings.members.status.${value}`) })))
const list = usePages({
  key: computed(() => ['core.members', 'list', status.value]),
  read: async (cursor, signal) => {
    const query = { status: status.value, limit: 50, ...at(cursor) }
    return (await api.GET('/api/v1/core/members', { params: { query }, signal })).data
  },
})
const columns = computed(() => [
  { key: 'display_name', label: t('settings.members.name'), rowHeader: true },
  { key: 'phone', label: t('settings.members.phone') },
  { key: 'status', label: t('settings.members.state') },
  { key: 'joined_at', label: t('settings.members.joined'), wideOnly: true },
])

const inviting = ref(false)
const again = ref<Member | null>(null)
function invite(member: Member | null): void {
  again.value = member
  inviting.value = true
}
</script>

<template>
  <div class="flex max-w-5xl flex-col gap-6">
    <PageIntro :text="t('settings.members.text')">
      <ActionButton permission="core.member.invite" @click="invite(null)">
        <UserPlus class="size-4" aria-hidden="true" />{{ t('settings.members.invite') }}
      </ActionButton>
    </PageIntro>
    <div class="overflow-x-auto">
      <HkSegmented v-model="status" :options="statuses" :label="t('settings.members.filter')" />
    </div>
    <QueryState :query="list" own-loading>
      <HkDataTable
        :columns="columns"
        :rows="list.rows.value"
        :row-key="(row) => row.id"
        :caption="t('settings.members.title')"
        :loading="list.isPending.value"
        :has-more="list.hasMore.value"
        :loading-more="list.loadingMore.value"
        @more="list.more()"
      >
        <template #cell-display_name="{ row }">
          <RouterLink
            :to="`/settings/members/${row.id}`"
            class="font-medium text-brand underline underline-offset-4"
            dir="auto"
          >
            {{ row.display_name ?? t('settings.members.noName') }}
          </RouterLink>
          <HkBadge v-if="row.is_owner" tone="brand" class="ms-2">{{ t('role.owner.name') }}</HkBadge>
          <HkBadge v-if="row.kind === 'service'" class="ms-2">{{ t('settings.members.service') }}</HkBadge>
        </template>
        <template #cell-phone="{ row }">
          <bdi dir="ltr" class="num whitespace-nowrap">{{ digits(row.phone ?? '') }}</bdi>
        </template>
        <template #cell-status="{ row }">
          <span class="inline-flex flex-wrap items-center gap-2">
            <HkBadge :tone="STATUS_TONE[row.status]">{{ t(`settings.members.status.${row.status}`) }}</HkBadge>
            <ActionButton
              v-if="row.status === 'invited'"
              permission="core.member.invite"
              variant="ghost"
              @click="invite(row)"
            >
              {{ t('settings.members.again') }}
            </ActionButton>
          </span>
        </template>
        <template #cell-joined_at="{ row }">
          <span class="num whitespace-nowrap">{{ row.joined_at ? dateTime(row.joined_at) : '' }}</span>
        </template>
        <template #empty>
          <HkEmptyState :icon="Users" :title="t('settings.members.empty')" :text="t('settings.members.emptyText')" />
        </template>
      </HkDataTable>
    </QueryState>
    <InviteDialog
      v-model:open="inviting"
      :again="again"
      @invited="queries.invalidateQueries({ queryKey: ['core.members'] })"
    />
  </div>
</template>

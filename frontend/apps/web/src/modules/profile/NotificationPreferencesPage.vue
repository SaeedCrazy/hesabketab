<script setup lang="ts">
import type { components } from '@hk/api-client'
import { useApi, useSession } from '@hk/auth'
import { HkAlert, HkCard, HkCheckbox, HkTable, toast } from '@hk/ui'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import QueryState from '../../components/QueryState.vue'
import { useNames } from '../../composables/names.ts'
import { useSubmit } from '../../composables/submit.ts'
import ProfileTabs from './ProfileTabs.vue'

type Channel = components['schemas']['NotificationPreferenceOut']['channel']

/** هر دسته خبر از کدام راه برسد. خبرهای امنیتی و لازم خاموش نمی‌شوند و همین گفته می‌شود. */
const CHANNELS: readonly Channel[] = ['in_app', 'sms', 'email']
const KEY = ['core.notification-preferences']

const { t } = useI18n()
const names = useNames()
const api = useApi()
const queries = useQueryClient()
const session = useSession()

const saved = useQuery({
  queryKey: KEY,
  queryFn: async ({ signal }) => (await api.GET('/api/v1/core/notification-preferences', { signal })).data.data,
})
/** فقط آنچه کاربر دست زده؛ خواندن دوبارهٔ پس‌زمینه انتخاب ذخیره‌نشده را پاک نمی‌کند */
const edits = ref<Record<string, boolean>>({})
const idOf = (category: string, channel: Channel): string => `${category}|${channel}`
type Preference = components['schemas']['NotificationPreferenceOut']
const isOn = (row: Preference): boolean => edits.value[idOf(row.category, row.channel)] ?? row.enabled
const changed = computed(() => (saved.data.value ?? []).filter((row) => !row.mandatory && isOn(row) !== row.enabled))
const rows = computed(() => {
  const lines = new Map<string, Partial<Record<Channel, Preference>>>()
  for (const row of saved.data.value ?? []) lines.set(row.category, { ...lines.get(row.category), [row.channel]: row })
  return Array.from(lines, ([category, channels]) => ({ category, channels }))
})
const columns = computed(() => [
  { key: 'category', label: t('profile.preferences.category'), rowHeader: true },
  ...CHANNELS.map((channel) => ({ key: channel, label: t(`profile.preferences.channel.${channel}`) })),
])

const save = useSubmit(
  async (key: string) =>
    api.PUT('/api/v1/core/notification-preferences', {
      params: { header: { 'Idempotency-Key': key } },
      body: {
        data: changed.value.map(({ category, channel, enabled }) => ({ category, channel, enabled: !enabled })),
      },
    }),
  ({ data }) => {
    queries.setQueryData(KEY, data.data)
    edits.value = {}
    toast(t('common.saved'), 'success')
  },
)
</script>

<template>
  <div class="flex max-w-3xl flex-col gap-6">
    <ProfileTabs />
    <HkCard :title="t('profile.preferences.card')" :subtitle="t('profile.preferences.text')">
      <QueryState :query="saved">
        <form class="flex flex-col gap-5" @submit.prevent="changed.length > 0 && save.submit()">
          <HkTable
            :columns="columns"
            :rows="rows"
            :row-key="(row) => row.category"
            :caption="t('profile.preferences.card')"
          >
            <template #cell-category="{ row }">{{ names.category(row.category) }}</template>
            <template v-for="channel in CHANNELS" :key="channel" #[`cell-${channel}`]="{ row }">
              <HkCheckbox
                v-if="row.channels[channel]"
                :model-value="isOn(row.channels[channel])"
                label-hidden
                :label="`${names.category(row.category)}: ${t(`profile.preferences.channel.${channel}`)}`"
                :disabled="row.channels[channel].mandatory || session.readOnly"
                @update:model-value="(on: boolean) => (edits[idOf(row.category, channel)] = on)"
              />
            </template>
          </HkTable>
          <HkAlert :live="false">{{ t('profile.preferences.mandatory') }}</HkAlert>
          <ProblemNotice v-if="save.problem.value" :problem="save.problem.value" />
          <FormActions
            :label="t('common.actions.save')"
            :pending="save.pending.value"
            :slow="save.slow.value"
            :disabled="changed.length === 0"
          />
        </form>
      </QueryState>
    </HkCard>
  </div>
</template>

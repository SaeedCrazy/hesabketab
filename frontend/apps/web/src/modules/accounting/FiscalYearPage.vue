<script setup lang="ts">
import type { components } from '@hk/api-client'
import { useApi, useCompany, useSession } from '@hk/auth'
import { HkAlert, HkBadge, HkCard, HkTable, toast } from '@hk/ui'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { readAll } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import { useRouteId } from '../../composables/route-id.ts'
import { policyFor, useReadiness } from '../settings/approvers.ts'
import { STEPS, YEAR_TONE, type Period, type Step } from './fiscal.ts'
import PeriodHistoryDialog from './PeriodHistoryDialog.vue'
import PeriodStatus from './PeriodStatus.vue'
import PeriodStepDialog from './PeriodStepDialog.vue'
import UnlockDialog from './UnlockDialog.vue'

type Request = components['schemas']['ApprovalRequestSummary']

const { t } = useI18n()
const { date } = useFormat()
const api = useApi()
const session = useSession()
const company = useCompany()
const queries = useQueryClient()
const id = useRouteId()
const KEY = ['ledger.fiscal-year', id]

const year = useQuery({
  queryKey: KEY,
  queryFn: async ({ signal }) =>
    (await api.GET('/api/v1/ledger/fiscal-years/{id}', { params: { path: { id } }, signal })).data,
})
const periods = computed(() => year.data.value?.periods ?? [])
/** سال شرکت دیگر از نشانی باز نمی‌شود: داده‌ها با شرکت بالای صفحه یکی می‌مانند. */
const elsewhere = computed(() => year.data.value !== undefined && year.data.value.company_id !== company.current?.id)

/** بی سیاست تأیید فعال، دورهٔ قفل‌شده دیگر باز نمی‌شود؛ این پیش از قفل کردن گفته می‌شود. */
const canLock = computed(() => session.access.can('ledger.period.lock'))
const policies = useQuery({
  queryKey: ['core.approval-policies', 'period'],
  queryFn: ({ signal }) =>
    readAll(async (page) => {
      const query = { subject_type: 'ledger.fiscal_period', is_active: true, ...page }
      return (await api.GET('/api/v1/core/approval-policies', { params: { query }, signal })).data
    }),
  enabled: computed(() => session.access.can('core.approval.policy.manage')),
})
const readiness = useReadiness()
/** `created`: قاعده هست، ولی این‌جا معلوم نمی‌شود که امروز کسی می‌تواند تأیید کند */
const cover = computed<'missing' | 'unknown' | 'stuck' | 'created' | 'ready'>(() => {
  const here = year.data.value?.company_id
  if (policies.data.value === undefined || here === undefined) return 'unknown'
  const policy = policyFor(policies.data.value, here)
  if (policy === undefined) return 'missing'
  const found = readiness.value(policy, here)
  return found === 'unknown' ? 'created' : found
})
/** قفل کردن در این حالت‌ها شاید برگشت نداشته باشد */
const risky = computed(() => ['missing', 'unknown', 'stuck'].includes(cover.value))

/** درخواست‌های باز کردن؛ آخرین درخواست هر دوره وضعیت همان قفل را می‌گوید */
const locked = computed(() => periods.value.filter((period) => period.status === 'locked').map((period) => period.id))
const requests = useQuery({
  queryKey: computed(() => ['core.approval-requests', 'period', locked.value]),
  queryFn: async ({ signal }) => {
    const query = {
      subject_type: 'ledger.fiscal_period',
      subject_id__in: locked.value.join(','),
      status__in: 'pending,approved',
      sort: '-created_at',
      limit: 100,
    }
    return (await api.GET('/api/v1/core/approval-requests', { params: { query }, signal })).data.data
  },
  enabled: computed(() => locked.value.length > 0 && session.access.can('core.approval.request.read')),
})
/** تأیید قفل پیشین به کار قفل تازه نمی‌آید: فقط درخواستی که پس از همین قفل ساخته شده است */
function requestOf(period: Period): Request | undefined {
  const since = Date.parse(period.status_changed_at ?? '')
  return requests.data.value?.find(
    (request) => request.subject_id === period.id && !(Date.parse(request.created_at) < since),
  )
}

const columns = computed(() => [
  { key: 'name', label: t('accounting.year.period'), rowHeader: true },
  { key: 'dates', label: t('accounting.years.dates'), wideOnly: true },
  { key: 'status', label: t('accounting.years.status'), wideOnly: true },
  { key: 'actions', label: t('accounting.dimensions.actions') },
])
const stepping = ref<{ period: Period; step: Step } | null>(null)
const history = ref<Period | null>(null)
const stepsOf = (period: Period): readonly Step[] =>
  year.data.value?.status === 'open' || period.status !== 'open'
    ? STEPS[period.status].filter((step) => session.access.can(step.permission))
    : []

async function reread(): Promise<void> {
  stepping.value = null
  await Promise.all([
    queries.invalidateQueries({ queryKey: KEY }),
    queries.invalidateQueries({ queryKey: ['ledger.period-history'] }),
    queries.invalidateQueries({ queryKey: ['core.approval-requests'] }),
  ])
}
async function done(message: string): Promise<void> {
  toast(message, 'success')
  await reread()
}
</script>

<template>
  <div class="flex max-w-4xl flex-col gap-6">
    <QueryState :query="year">
      <HkAlert v-if="elsewhere" tone="warning">
        {{ t('accounting.year.otherCompany') }}
        <RouterLink to="/settings/accounting/fiscal-years" class="font-medium underline underline-offset-4">
          {{ t('accounting.years.title') }}
        </RouterLink>
      </HkAlert>
      <template v-else-if="year.data.value">
        <HkCard :title="year.data.value.name">
          <template #actions>
            <HkBadge :tone="YEAR_TONE[year.data.value.status]">
              {{ t(`accounting.years.state.${year.data.value.status}`) }}
            </HkBadge>
          </template>
          <p class="num text-sm text-default">
            {{
              t('accounting.years.range', {
                from: date(year.data.value.start_date),
                to: date(year.data.value.end_date),
              })
            }}
          </p>
          <p v-if="year.data.value.finalized_through" class="mt-2 text-xs leading-6 text-muted">
            {{ t('accounting.year.finalized', { date: date(year.data.value.finalized_through) }) }}
          </p>
        </HkCard>

        <HkAlert :live="false" :title="t('accounting.year.howTitle')">
          <ul class="list-disc ps-5">
            <li>{{ t('accounting.year.howSoft') }}</li>
            <li>{{ t('accounting.year.howClosed') }}</li>
            <li>{{ t('accounting.year.howLocked') }}</li>
          </ul>
        </HkAlert>
        <HkAlert v-if="canLock && risky" tone="warning" :live="false" :title="t('accounting.policy.title')">
          <p>{{ t(`accounting.policy.${cover}`) }}</p>
          <RouterLink
            v-if="cover !== 'unknown'"
            :to="cover === 'missing' ? '/settings/approvals?new=ledger.fiscal_period' : '/settings/approvals'"
            class="mt-1 inline-block font-medium underline underline-offset-4"
          >
            {{ cover === 'missing' ? t('accounting.policy.create') : t('accounting.policy.see') }}
          </RouterLink>
        </HkAlert>
        <HkAlert v-else-if="canLock" :live="false">{{ t(`accounting.policy.${cover}`) }}</HkAlert>

        <HkTable
          :columns="columns"
          :rows="periods"
          :row-key="(row) => row.id"
          :caption="t('accounting.year.periods', { year: year.data.value.name })"
        >
          <template #cell-name="{ row }">
            <span class="font-medium">{{ row.name }}</span>
            <span class="num block text-xs text-muted md:hidden">
              {{ t('accounting.years.range', { from: date(row.start_date), to: date(row.end_date) }) }}
            </span>
            <PeriodStatus :period="row" :request="requestOf(row)" class="mt-1 md:hidden" />
          </template>
          <template #cell-dates="{ row }">
            <span class="num">
              {{ t('accounting.years.range', { from: date(row.start_date), to: date(row.end_date) }) }}
            </span>
          </template>
          <template #cell-status="{ row }"><PeriodStatus :period="row" :request="requestOf(row)" /></template>
          <template #cell-actions="{ row }">
            <span class="flex flex-wrap gap-1">
              <ActionButton
                v-for="step in stepsOf(row)"
                :key="step.name"
                :permission="step.permission"
                variant="ghost"
                :disabled="step.name === 'unlock' && requestOf(row)?.status === 'pending'"
                @click="stepping = { period: row, step }"
              >
                {{ t(`accounting.period.${step.name}.action`) }}
              </ActionButton>
              <ActionButton reads variant="ghost" @click="history = row">{{
                t('accounting.history.short')
              }}</ActionButton>
            </span>
          </template>
        </HkTable>
      </template>
    </QueryState>
    <UnlockDialog
      v-if="stepping?.step.name === 'unlock'"
      :period="stepping.period"
      :approved="requestOf(stepping.period)?.status === 'approved' ? requestOf(stepping.period) : undefined"
      @close="stepping = null"
      @asked="done(t('accounting.unlock.asked'))"
      @opened="done(t('common.saved'))"
    />
    <PeriodStepDialog
      v-else-if="stepping"
      :period="stepping.period"
      :step="stepping.step"
      :warn="stepping.step.name === 'lock' && risky ? t(`accounting.policy.${cover}`) : ''"
      @close="stepping = null"
      @done="done(t('common.saved'))"
    />
    <PeriodHistoryDialog v-if="history" :period="history" @close="history = null" />
  </div>
</template>

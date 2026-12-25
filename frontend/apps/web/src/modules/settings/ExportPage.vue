<script setup lang="ts">
import { HkProblem, type components } from '@hk/api-client'
import { useApi, useSession } from '@hk/auth'
import { formatJalali } from '@hk/jalali'
import { HkAlert, HkBadge, HkCard, HkLoadingState } from '@hk/ui'
import { Download, FolderDown } from '@lucide/vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import ActionButton from '../../components/ActionButton.vue'
import PageIntro from '../../components/PageIntro.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import { useSubmit } from '../../composables/submit.ts'
import { useTextOr } from '../../composables/maybe-text.ts'
import { tehranDay } from '../../composables/tehran.ts'

type Export = components['schemas']['ExportOut']
const TONE = { queued: 'brand', running: 'brand', completed: 'success', failed: 'danger', expired: 'neutral' } as const

const { t } = useI18n()
const textOr = useTextOr()
const { digits, dateTime } = useFormat()
const api = useApi()
const session = useSession()
const queries = useQueryClient()
const route = useRoute()
const router = useRouter()

/**
 * API فهرست خروجی‌ها را ندارد. شناسهٔ خروجی در نشانی می‌ماند تا با تازه کردن صفحه گم نشود، و اگر نبود آخرین خروجی از فهرست
 * کارهای پس‌زمینه پیدا می‌شود.
 */
const jobs = useQuery({
  queryKey: ['core.jobs', 'exports'],
  queryFn: async ({ signal }) => {
    const query = { kind: 'core.export.build', limit: 10 }
    return (await api.GET('/api/v1/core/jobs', { params: { query }, signal })).data.data
  },
  enabled: computed(() => route.query.export === undefined && session.access.can('core.job.read')),
})
const id = computed(() => {
  const found = route.query.export ?? jobs.data.value?.map((job) => job.result?.export_id).find(Boolean)
  return typeof found === 'string' ? (found as Export['id']) : undefined
})
const isRunning = (it: Export | undefined): boolean => it?.status === 'queued' || it?.status === 'running'
const isRefused = (error: unknown): boolean => error instanceof HkProblem && error.status === 403
const latest = useQuery({
  queryKey: computed(() => ['core.jobs', 'export', id.value]),
  queryFn: async ({ signal }) => {
    if (id.value === undefined) throw new Error('no export')
    return (await api.GET('/api/v1/core/exports/{id}', { params: { path: { id: id.value } }, signal })).data
  },
  enabled: computed(() => id.value !== undefined && session.access.can('core.export.download')),
  // کسی که پنجرهٔ تأیید را بست، هر پنج ثانیه دوباره با آن روبه‌رو نمی‌شود؛ «تلاش دوباره» هنوز هست
  refetchInterval: ({ state }) => (isRunning(state.data) && !isRefused(state.error) ? 5000 : false),
})
const failure = computed(() => {
  const code = latest.data.value?.error?.code
  return textOr(`errors.${code ?? ''}.detail`, t('settings.export.failed'))
})
const size = computed(() => {
  const bytes = latest.data.value?.size_bytes ?? 0
  return bytes >= 1024 * 1024
    ? `${digits(Math.ceil(bytes / (1024 * 1024)))} ${t('settings.unit.mb')}`
    : `${digits(Math.ceil(bytes / 1024))} ${t('settings.unit.kb')}`
})

/** وضعیت و خود پرونده فقط به کسی نشان داده می‌شود که اجازهٔ گرفتنش را دارد؛ دیگری باید بداند درخواستش پذیرفته شده است */
const mayTake = session.access.can('core.export.download')
const asked = ref(false)
const start = useSubmit(
  async (key: string) =>
    (
      await api.POST('/api/v1/core/exports', {
        params: { header: { 'Idempotency-Key': key } },
        body: { purpose: 'backup' },
      })
    ).data,
  async (created) => {
    if (!mayTake) return void (asked.value = true)
    queries.setQueryData(['core.jobs', 'export', created.id], created)
    await router.replace({ query: { export: created.id } })
  },
)
/** دانلود از همان دروازهٔ نشست می‌گذرد تا اگر تأیید دوم کهنه است همین‌جا پرسیده شود. */
const download = useSubmit(async () => {
  const row = latest.data.value
  if (row === undefined) throw new Error('no export')
  const { data } = await api.GET('/api/v1/core/exports/{id}/download', {
    params: { path: { id: row.id } },
    parseAs: 'blob',
  })
  const link = document.createElement('a')
  link.href = URL.createObjectURL(data)
  // روز ساخت به وقت تهران و تاریخ شمسی، با رقم لاتین تا در هر سیستم‌عاملی نام درستی باشد
  link.download = `hesabketab-${formatJalali(tehranDay(row.created_at), 'YYYY-MM-DD', { digits: 'latin' })}.hkx`
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000)
})
</script>

<template>
  <div class="flex max-w-3xl flex-col gap-6">
    <PageIntro :text="t('settings.export.text')">
      <ActionButton
        permission="core.export.create"
        reads
        :loading="start.pending.value"
        :disabled="asked || isRunning(latest.data.value)"
        @click="start.submit()"
      >
        <FolderDown class="size-4" aria-hidden="true" />{{ t('settings.export.create') }}
      </ActionButton>
    </PageIntro>
    <ProblemNotice v-if="start.problem.value" :problem="start.problem.value" />
    <HkAlert v-if="asked" tone="success">{{ t('settings.export.asked') }}</HkAlert>
    <HkAlert tone="warning" :live="false">{{ t('settings.export.care') }}</HkAlert>
    <HkCard v-if="id !== undefined && latest.isEnabled.value" :title="t('settings.export.latest')">
      <QueryState :query="latest">
        <div v-if="latest.data.value" class="flex flex-col gap-4">
          <p class="flex flex-wrap items-center gap-3 text-sm text-default" role="status">
            <HkBadge :tone="TONE[latest.data.value.status]">
              {{ t(`settings.export.status.${latest.data.value.status}`) }}
            </HkBadge>
            <span class="num">{{ dateTime(latest.data.value.created_at) }}</span>
          </p>
          <HkLoadingState v-if="isRunning(latest.data.value)" :label="t('settings.export.wait')" />
          <template v-if="latest.data.value.status === 'completed'">
            <p class="text-sm leading-7 text-secondary">
              {{ t('settings.export.ready', { size }) }}
              <template v-if="latest.data.value.expires_at">
                {{ t('settings.export.until', { time: dateTime(latest.data.value.expires_at) }) }}
              </template>
            </p>
            <ProblemNotice v-if="download.problem.value" :problem="download.problem.value" />
            <ActionButton
              permission="core.export.download"
              reads
              class="self-start"
              :loading="download.pending.value"
              @click="download.submit()"
            >
              <Download class="size-4" aria-hidden="true" />{{ t('settings.export.download') }}
            </ActionButton>
          </template>
          <HkAlert v-if="latest.data.value.status === 'failed'" tone="danger">{{ failure }}</HkAlert>
          <p v-if="latest.data.value.status === 'expired'" class="text-sm text-secondary">
            {{ t('settings.export.expired') }}
          </p>
        </div>
      </QueryState>
    </HkCard>
  </div>
</template>

<script setup lang="ts">
import { useApi, useCompany, useSession } from '@hk/auth'
import { HkBadge, HkCard, HkEmptyState, HkLoadingState } from '@hk/ui'
import { ArrowLeft, Check, CircleDashed, PartyPopper } from '@lucide/vue'
import { useQuery } from '@tanstack/vue-query'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import QueryState from '../../components/QueryState.vue'
import { localLink } from '../../components/setup-tasks.ts'
import SetupTaskList from '../../components/SetupTaskList.vue'
import { useTextOr } from '../../composables/maybe-text.ts'

/** پیشخوان: گام‌های راه‌اندازی کسب‌وکار و کارهای مانده برای نخستین سند. کارت‌های مالی با بخش سندها می‌آید. */
const { t } = useI18n()
const textOr = useTextOr()
const api = useApi()
const session = useSession()
const company = useCompany()
const router = useRouter()

const seesSteps = computed(() => session.access.can('core.member.read'))
const seesTasks = computed(
  () => company.id !== null && session.access.can('core.setting.read', { company: company.id }),
)

const onboarding = useQuery({
  queryKey: ['core.onboarding'],
  queryFn: async ({ signal }) => (await api.GET('/api/v1/core/onboarding', { signal })).data,
  enabled: seesSteps,
})
const tasks = useQuery({
  queryKey: computed(() => ['core.setup-tasks', company.id]),
  queryFn: async ({ signal }) => {
    if (company.id === null) return []
    const params = { query: { company_id: company.id } }
    return (await api.GET('/api/v1/core/setup-tasks', { params, signal })).data.tasks
  },
  enabled: seesTasks,
})

/** هر دو کارت با هم دیده می‌شوند؛ کارتی که دیرتر برسد دیگری را زیر انگشت کاربر جابه‌جا می‌کند */
const waiting = computed(
  () => (seesTasks.value && tasks.isPending.value) || (seesSteps.value && onboarding.isPending.value),
)

/** گامی که صفحه‌اش هنوز در برنامه نیست پیوند نمی‌شود */
const linkOf = (link: string): string | null => {
  const local = localLink(link)
  return local !== null && router.resolve(local).name !== 'not-found' ? local : null
}
const TONE = { done: 'success', pending: 'warning', not_needed: 'neutral' } as const
</script>

<template>
  <div class="flex max-w-4xl flex-col gap-6">
    <h2 class="text-xl font-bold text-strong">
      {{ t('home.dashboard.welcome', { name: session.me?.display_name ?? '' }) }}
    </h2>

    <HkCard v-if="company.companies.length === 0">
      <HkEmptyState :title="t('home.noCompany.title')" :text="t('home.noCompany.text')">
        <RouterLink v-if="session.access.can('core.company.manage')" to="/settings/companies" class="btn-primary mt-2">
          {{ t('home.noCompany.create') }}
        </RouterLink>
      </HkEmptyState>
    </HkCard>

    <HkLoadingState v-if="waiting" :label="t('common.loading')" />
    <HkCard v-if="seesTasks && !waiting" :title="t('home.tasks.title')" :subtitle="t('home.tasks.subtitle')">
      <QueryState :query="tasks">
        <SetupTaskList v-if="(tasks.data.value ?? []).length > 0" :tasks="tasks.data.value ?? []" />
        <p v-else class="flex items-center gap-2 text-sm text-success">
          <Check class="size-4" aria-hidden="true" />{{ t('home.tasks.none') }}
        </p>
      </QueryState>
    </HkCard>

    <HkCard v-if="seesSteps && !waiting" :title="t('home.steps.title')" :subtitle="t('home.steps.subtitle')">
      <QueryState :query="onboarding">
        <p v-if="onboarding.data.value?.completed" class="flex items-center gap-2 text-sm text-success">
          <PartyPopper class="size-4" aria-hidden="true" />{{ t('home.steps.completed') }}
        </p>
        <ol v-else class="flex flex-col divide-y divide-subtle">
          <li v-for="step in onboarding.data.value?.steps ?? []" :key="step.code" class="flex items-center gap-3 py-3">
            <component
              :is="step.state === 'done' ? Check : CircleDashed"
              class="size-5 shrink-0"
              :class="step.state === 'done' ? 'text-success' : 'text-muted'"
              aria-hidden="true"
            />
            <span class="min-w-0 flex-1 text-sm leading-6 text-default">{{ textOr(step.title_key, step.code) }}</span>
            <HkBadge :tone="TONE[step.state]">{{ t(`home.steps.state.${step.state}`) }}</HkBadge>
            <RouterLink
              v-if="linkOf(step.link) && step.state === 'pending'"
              :to="linkOf(step.link) ?? '/'"
              class="grid size-10 shrink-0 place-items-center rounded-lg text-brand hover:bg-hover"
              :aria-label="t('home.steps.open', { step: textOr(step.title_key, step.code) })"
            >
              <ArrowLeft class="size-4 ltr:-scale-x-100" aria-hidden="true" />
            </RouterLink>
          </li>
        </ol>
      </QueryState>
    </HkCard>

    <p v-if="!seesSteps && !seesTasks && company.companies.length > 0" class="text-sm leading-7 text-secondary">
      {{ t('home.dashboard.nothing') }}
    </p>
  </div>
</template>

<script setup lang="ts">
import { useApi, useCompany, useSession } from '@hk/auth'
import { todayIso } from '@hk/jalali'
import { faSearchKey } from '@hk/text'
import { HkAlert, HkBadge, HkCard, HkFormField, HkInput, toast } from '@hk/ui'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { readAll, REFERENCE } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import PageIntro from '../../components/PageIntro.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import { useNames } from '../../composables/names.ts'
import { useSubmit } from '../../composables/submit.ts'
import { byModule, comingRule, defaultRule, isPlain, type PostingKey } from './mapping.ts'
import MappingDialog from './MappingDialog.vue'

const { t } = useI18n()
const { digits, date } = useFormat()
const names = useNames()
const api = useApi()
const session = useSession()
const company = useCompany()
const queries = useQueryClient()
const route = useRoute()
const router = useRouter()
const today = todayIso()

const id = company.current?.id
function here(): NonNullable<typeof id> {
  if (id === undefined) throw new Error('no company')
  return id
}

const keys = useQuery({
  queryKey: ['ledger.posting-keys'],
  queryFn: ({ signal }) =>
    readAll(async (query) => (await api.GET('/api/v1/ledger/posting-keys', { params: { query }, signal })).data),
  staleTime: REFERENCE,
})
const rules = useQuery({
  queryKey: ['ledger.mapping', id, 'rules'],
  queryFn: ({ signal }) =>
    readAll(async (page) => {
      const params = { path: { id: here() }, query: { ...page, is_active: true } }
      return (await api.GET('/api/v1/ledger/companies/{id}/posting-rules', { params, signal })).data
    }),
})
const readiness = useQuery({
  queryKey: ['ledger.mapping', id, 'readiness'],
  queryFn: async ({ signal }) =>
    (await api.GET('/api/v1/ledger/companies/{id}/mapping/readiness', { params: { path: { id: here() } }, signal }))
      .data.tasks,
})
const config = useQuery({
  queryKey: ['ledger.config', id],
  queryFn: async ({ signal }) =>
    (await api.GET('/api/v1/ledger/companies/{id}/config', { params: { path: { id: here() } }, signal })).data,
})

const search = ref('')
const groups = computed(() => {
  const words = faSearchKey(search.value).split(' ').filter(Boolean)
  const shown = (keys.data.value ?? []).filter((key) => {
    const rule = defaultRule(rules.data.value ?? [], key.key, today)
    const text = faSearchKey(`${key.name_fa} ${rule?.account_code ?? ''} ${rule?.account_name ?? ''}`)
    return words.every((word) => text.includes(word))
  })
  return byModule(shown)
})
const special = (key: PostingKey) =>
  (rules.data.value ?? []).filter((rule) => rule.posting_key === key.key && !isPlain(rule))
/** null یعنی همهٔ بخش‌ها حساب پیش‌فرض دارند */
const isMapped = (module: string): boolean => config.data.value?.mapped_modules?.includes(module) ?? true

/** پیوند خطای «حساب پیش‌فرض کم است» همین پنجره را باز می‌کند */
const wanted = computed(() => keys.data.value?.find(({ key }) => key === route.query['key']))
const ask = (key: string | undefined): void => void router.replace({ query: key === undefined ? {} : { key } })
const suggestion = computed(() => readiness.data.value?.find((task) => task.posting_key === wanted.value?.key))

const enable = useSubmit(
  async (key: string, module: string) =>
    api.POST('/api/v1/ledger/companies/{id}/mapping/modules/{module}', {
      params: { path: { id: here(), module }, header: { 'Idempotency-Key': key } },
    }),
  () => saved(),
)
async function reread(): Promise<void> {
  ask(undefined)
  await Promise.all([
    queries.invalidateQueries({ queryKey: ['ledger.mapping', id] }),
    queries.invalidateQueries({ queryKey: ['ledger.config', id] }),
    queries.invalidateQueries({ queryKey: ['core.onboarding'] }),
  ])
}
async function saved(): Promise<void> {
  toast(t('common.saved'), 'success')
  await reread()
}
</script>

<template>
  <div class="flex max-w-4xl flex-col gap-6">
    <PageIntro :text="t('accounting.mapping.text')" />
    <QueryState :query="[keys, rules, readiness, config]">
      <HkAlert
        v-if="readiness.data.value && readiness.data.value.length > 0"
        tone="warning"
        :title="t('accounting.mapping.tasks')"
      >
        <ul class="flex flex-col gap-2">
          <li v-for="task in readiness.data.value" :key="task.posting_key">
            <p>{{ task.detail }}</p>
            <button
              v-if="session.access.can('ledger.mapping.manage')"
              type="button"
              class="min-h-9 font-medium underline underline-offset-4"
              @click="ask(task.posting_key)"
            >
              {{ t('accounting.mapping.choose') }}
            </button>
          </li>
        </ul>
      </HkAlert>
      <HkFormField :label="t('accounting.mapping.search')">
        <HkInput v-model="search" type="search" dir="auto" autocomplete="off" />
      </HkFormField>
      <p v-if="groups.length === 0" class="py-6 text-center text-sm text-muted" role="status">
        {{ t('accounting.mapping.nothing') }}
      </p>
      <HkCard v-for="group in groups" :key="group.module" :title="names.module(group.module)">
        <template v-if="!isMapped(group.module)" #actions>
          <ActionButton
            permission="ledger.mapping.manage"
            variant="ghost"
            :loading="enable.pending.value"
            @click="enable.submit(group.module)"
          >
            {{ t('accounting.mapping.enable') }}
          </ActionButton>
        </template>
        <p v-if="!isMapped(group.module)" class="mb-3 text-sm leading-7 text-secondary">
          {{ t('accounting.mapping.notUsed') }}
        </p>
        <ul class="flex flex-col divide-y divide-subtle">
          <li v-for="key in group.keys" :key="key.key" class="flex flex-wrap items-center gap-3 py-3">
            <div class="min-w-0 flex-1">
              <p class="text-sm font-medium text-default">{{ key.name_fa }}</p>
              <p v-if="defaultRule(rules.data.value ?? [], key.key, today)" class="text-sm text-secondary">
                <bdi dir="ltr" class="num text-xs text-muted">{{
                  digits(defaultRule(rules.data.value ?? [], key.key, today)?.account_code ?? '')
                }}</bdi>
                {{ defaultRule(rules.data.value ?? [], key.key, today)?.account_name }}
              </p>
              <HkBadge v-else tone="warning">{{ t('accounting.mapping.none') }}</HkBadge>
              <p v-if="comingRule(rules.data.value ?? [], key.key, today)" class="text-xs leading-6 text-muted">
                {{
                  t('accounting.mapping.coming', {
                    date: date(comingRule(rules.data.value ?? [], key.key, today)?.valid_from ?? today),
                    account: comingRule(rules.data.value ?? [], key.key, today)?.account_name ?? '',
                  })
                }}
              </p>
              <p v-for="rule in special(key)" :key="rule.id" class="text-xs leading-6 text-muted">
                {{ t('accounting.mapping.special', { account: rule.account_name }) }}
              </p>
            </div>
            <ActionButton permission="ledger.mapping.manage" variant="ghost" @click="ask(key.key)">
              {{ t('accounting.mapping.change') }}
            </ActionButton>
          </li>
        </ul>
      </HkCard>
      <ProblemNotice v-if="enable.problem.value" :problem="enable.problem.value" />
    </QueryState>
    <MappingDialog
      v-if="wanted && rules.data.value && session.access.can('ledger.mapping.manage')"
      :key="wanted.key"
      :posting="wanted"
      :rule="defaultRule(rules.data.value, wanted.key, today)"
      :suggested="suggestion?.suggested_account_id ?? null"
      @close="ask(undefined)"
      @saved="saved"
      @stale="reread"
    />
  </div>
</template>

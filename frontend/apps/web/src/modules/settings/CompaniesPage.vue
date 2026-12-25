<script setup lang="ts">
import { useApi, useCompany, useSession } from '@hk/auth'
import { HkBadge, HkCard, HkEmptyState, toast } from '@hk/ui'
import { Building2, Plus } from '@lucide/vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag, readAll } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import ConfirmDialog from '../../components/ConfirmDialog.vue'
import PageIntro from '../../components/PageIntro.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import BranchDialog from './BranchDialog.vue'
import type { BranchRow, CompanyRow } from './companies.ts'
import CompanyDialog from './CompanyDialog.vue'

const { t } = useI18n()
const { digits } = useFormat()
const api = useApi()
const mine = useCompany()
const session = useSession()
const queries = useQueryClient()

const companies = useQuery({
  queryKey: ['core.companies'],
  queryFn: ({ signal }) =>
    readAll(async (query) => (await api.GET('/api/v1/core/companies', { params: { query }, signal })).data),
})
const branches = useQuery({
  queryKey: ['core.branches'],
  queryFn: ({ signal }) =>
    readAll(async (query) => (await api.GET('/api/v1/core/branches', { params: { query }, signal })).data),
  enabled: computed(() => session.access.can('core.branch.manage')),
})
const branchesOf = (company: CompanyRow): readonly BranchRow[] =>
  (branches.data.value ?? []).filter((branch) => branch.company_id === company.id)

/** کد «A1» همان‌طور که نوشته شده دیده می‌شود؛ رقم فارسی کنار حرف لاتین خواندنی نیست */
const codeOf = (code: string): string => (/^\d+$/u.test(code) ? digits(code) : `\u2068${code}\u2069`)

const editing = ref<CompanyRow | null>(null)
const companyOpen = ref(false)
function edit(company: CompanyRow | null): void {
  editing.value = company
  companyOpen.value = true
}
const place = ref<{ company: CompanyRow; branch: BranchRow | null } | null>(null)
const toggling = ref<{ company: CompanyRow; branch?: BranchRow } | null>(null)
const turnedOff = computed(() => (toggling.value?.branch ?? toggling.value?.company)?.is_active === true)
const question = computed(() => {
  const what = toggling.value?.branch === undefined ? 'company' : 'branch'
  return `settings.${what}.${turnedOff.value ? 'off' : 'on'}`
})

async function run(key: string): Promise<unknown> {
  if (toggling.value === null) throw new Error('nothing to change')
  const { company, branch } = toggling.value
  const row = branch ?? company
  const params = { path: { id: row.id }, header: { 'If-Match': etag(row), 'Idempotency-Key': key } }
  const body = { is_active: !row.is_active }
  return branch === undefined
    ? api.PATCH('/api/v1/core/companies/{id}', { params, body })
    : api.PATCH('/api/v1/core/branches/{id}', { params, body })
}
async function reread(): Promise<void> {
  await Promise.all([
    queries.invalidateQueries({ queryKey: ['core.companies'] }),
    queries.invalidateQueries({ queryKey: ['core.branches'] }),
    mine.load(), // شرکت تازه همان لحظه در انتخاب‌گر بالای صفحه می‌آید
  ])
}
async function saved(): Promise<void> {
  toast(t('common.saved'), 'success')
  await reread()
}
async function stale(): Promise<void> {
  companyOpen.value = false
  place.value = null
  await reread()
}
</script>

<template>
  <div class="flex max-w-4xl flex-col gap-6">
    <PageIntro :text="t('settings.companies.text')">
      <ActionButton permission="core.company.manage" @click="edit(null)">
        <Plus class="size-4" aria-hidden="true" />{{ t('settings.companies.create') }}
      </ActionButton>
    </PageIntro>
    <QueryState :query="companies">
      <HkCard v-if="companies.data.value?.length === 0">
        <HkEmptyState :icon="Building2" :title="t('home.noCompany.title')" :text="t('home.noCompany.text')" />
      </HkCard>
      <HkCard
        v-for="item in companies.data.value ?? []"
        :key="item.id"
        :title="item.name"
        :subtitle="t('settings.companies.codeIs', { code: codeOf(item.code) })"
      >
        <template #actions>
          <HkBadge v-if="item.kind === 'rehearsal'" tone="brand">{{ t('settings.companies.rehearsal') }}</HkBadge>
          <HkBadge v-if="!item.is_active" tone="warning">{{ t('common.inactive') }}</HkBadge>
        </template>
        <dl class="mb-4 grid gap-3 text-sm sm:grid-cols-3">
          <div>
            <dt class="text-xs text-muted">{{ t('settings.company.kind') }}</dt>
            <dd>{{ t(`settings.company.${item.entity_type}`) }}</dd>
          </div>
          <div>
            <dt class="text-xs text-muted">
              {{ item.entity_type === 'legal' ? t('settings.company.nationalId') : t('settings.company.nationalCode') }}
            </dt>
            <dd>
              <bdi v-if="item.national_id" dir="ltr" class="num">{{ digits(item.national_id) }}</bdi>
              <span v-else class="text-muted">{{ t('settings.company.unknown') }}</span>
            </dd>
          </div>
          <div>
            <dt class="text-xs text-muted">{{ t('settings.company.economicCode') }}</dt>
            <dd>
              <bdi v-if="item.economic_code" dir="ltr" class="num">{{ digits(item.economic_code) }}</bdi>
              <span v-else class="text-muted">{{ t('settings.company.unknown') }}</span>
            </dd>
          </div>
        </dl>
        <template v-if="branches.isEnabled.value">
          <h3 class="text-sm font-bold text-strong">{{ t('settings.companies.branches') }}</h3>
          <QueryState :query="branches">
            <ul class="flex flex-col divide-y divide-subtle">
              <li v-for="branch in branchesOf(item)" :key="branch.id" class="flex flex-wrap items-center gap-2 py-2">
                <span class="min-w-0 flex-1 text-sm text-default">
                  {{ branch.name }}
                  <HkBadge v-if="!branch.is_active" tone="warning" class="ms-2">{{ t('common.inactive') }}</HkBadge>
                </span>
                <ActionButton
                  permission="core.branch.manage"
                  variant="ghost"
                  :label="t('settings.branch.editNamed', { name: branch.name })"
                  @click="place = { company: item, branch }"
                >
                  {{ t('common.actions.edit') }}
                </ActionButton>
                <ActionButton
                  permission="core.branch.manage"
                  variant="ghost"
                  :label="t(`settings.branch.${branch.is_active ? 'off' : 'on'}Named`, { name: branch.name })"
                  @click="toggling = { company: item, branch }"
                >
                  {{ branch.is_active ? t('common.actions.deactivate') : t('common.actions.activate') }}
                </ActionButton>
              </li>
            </ul>
            <p v-if="branchesOf(item).length === 0" class="py-2 text-sm text-muted">
              {{ t('settings.companies.noBranch') }}
            </p>
          </QueryState>
        </template>
        <template #footer>
          <div class="flex flex-wrap gap-2">
            <ActionButton permission="core.company.manage" variant="ghost" @click="edit(item)">
              {{ t('settings.company.edit') }}
            </ActionButton>
            <ActionButton
              permission="core.branch.manage"
              variant="ghost"
              @click="place = { company: item, branch: null }"
            >
              {{ t('settings.branch.create') }}
            </ActionButton>
            <ActionButton permission="core.company.manage" variant="ghost" @click="toggling = { company: item }">
              {{ item.is_active ? t('common.actions.deactivate') : t('common.actions.activate') }}
            </ActionButton>
          </div>
        </template>
      </HkCard>
    </QueryState>
    <CompanyDialog
      v-model:open="companyOpen"
      :company="editing"
      :others="companies.data.value ?? []"
      @saved="saved"
      @stale="stale"
    />
    <BranchDialog
      v-if="place"
      open
      :company="place.company"
      :branch="place.branch"
      :others="branchesOf(place.company)"
      @update:open="(open: boolean) => (place = open ? place : null)"
      @saved="saved"
      @stale="stale"
    />
    <ConfirmDialog
      v-if="toggling"
      open
      :title="t(`${question}.action`)"
      :text="t(`${question}.text`)"
      :action="t(`${question}.action`)"
      :danger="turnedOff"
      :run="run"
      @update:open="(open: boolean) => (toggling = open ? toggling : null)"
      @done="saved"
      @stale="reread"
    />
  </div>
</template>

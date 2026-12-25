<script setup lang="ts">
import { useApi, useCompany } from '@hk/auth'
import { HkAlert, HkBadge, HkCard, HkEmptyState, toast } from '@hk/ui'
import { Plus, ShieldCheck } from '@lucide/vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { etag, readAll } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import ConfirmDialog from '../../components/ConfirmDialog.vue'
import MoneyText from '../../components/MoneyText.vue'
import PageIntro from '../../components/PageIntro.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import { useTextOr } from '../../composables/maybe-text.ts'
import { useReadiness } from './approvers.ts'
import { SUBJECTS, type Policy } from './policies.ts'
import PolicyDialog from './PolicyDialog.vue'

const { t } = useI18n()
const textOr = useTextOr()
const { digits } = useFormat()
const api = useApi()
const company = useCompany()
const queries = useQueryClient()
const route = useRoute()
const router = useRouter()

const policies = useQuery({
  queryKey: ['core.approval-policies'],
  queryFn: ({ signal }) =>
    readAll(async (query) => (await api.GET('/api/v1/core/approval-policies', { params: { query }, signal })).data),
})
const subjectOf = (code: string): string => textOr(`settings.policy.subject.${code}`, code)
const placeOf = (policy: Policy): string =>
  policy.company_id === null
    ? t('settings.policy.everywhere')
    : (company.companies.find(({ id }) => id === policy.company_id)?.name ?? t('settings.member.otherCompany'))

/** سیاستی که کسی نیست تأییدش کند، تا روزی که لازم شود بی‌عیب دیده می‌شد */
const readiness = useReadiness()
const isStuck = (policy: Policy): boolean => {
  const at = policy.company_id ?? company.current?.id
  return policy.is_active && at !== undefined && readiness.value(policy, at) === 'stuck'
}

/** صفحهٔ سال مالی با `?new=<موضوع>` به همین‌جا می‌آید تا فرم آماده باز شود. */
const asked = SUBJECTS.find(({ code }) => code === route.query.new)?.code
const editing = ref<Policy | null>(null)
const open = ref(asked !== undefined)
function edit(policy: Policy | null): void {
  editing.value = policy
  open.value = true
}
function setOpen(now: boolean): void {
  open.value = now
  if (!now && route.query.new !== undefined) void router.replace({ query: {} })
}
const toggling = ref<Policy | null>(null)

async function reread(): Promise<void> {
  open.value = false
  await queries.invalidateQueries({ queryKey: ['core.approval-policies'] })
}
async function saved(): Promise<void> {
  toast(t('common.saved'), 'success')
  await reread()
}
async function toggle(key: string): Promise<unknown> {
  const policy = toggling.value
  if (policy === null) throw new Error('nothing to change')
  return api.PATCH('/api/v1/core/approval-policies/{id}', {
    params: { path: { id: policy.id }, header: { 'If-Match': etag(policy), 'Idempotency-Key': key } },
    body: { is_active: !policy.is_active },
  })
}
</script>

<template>
  <div class="flex max-w-4xl flex-col gap-6">
    <PageIntro :text="t('settings.approvals.text')">
      <ActionButton permission="core.approval.policy.manage" @click="edit(null)">
        <Plus class="size-4" aria-hidden="true" />{{ t('settings.approvals.create') }}
      </ActionButton>
    </PageIntro>
    <QueryState :query="policies">
      <HkCard v-if="policies.data.value?.length === 0">
        <HkEmptyState
          :icon="ShieldCheck"
          :title="t('settings.approvals.empty')"
          :text="t('settings.approvals.emptyText')"
        />
      </HkCard>
      <HkCard
        v-for="policy in policies.data.value ?? []"
        :key="policy.id"
        :title="policy.name"
        :subtitle="`${subjectOf(policy.subject_type)} · ${placeOf(policy)}`"
      >
        <template #actions>
          <HkBadge :tone="policy.is_active ? 'success' : 'neutral'">
            {{ policy.is_active ? t('common.active') : t('common.inactive') }}
          </HkBadge>
        </template>
        <p class="text-sm leading-7 text-default">
          {{ t('settings.approvals.summary', { steps: digits(policy.steps.length) }) }}
          <template v-if="policy.enforce_sod">· {{ t('settings.approvals.byOthers') }}</template>
        </p>
        <p v-if="policy.min_amount !== null" class="text-sm leading-7 text-default">
          {{ t('settings.approvals.from') }} <MoneyText :amount="policy.min_amount" />
        </p>
        <HkAlert v-if="isStuck(policy)" tone="warning" :live="false" class="mt-3">
          {{ t('settings.approvals.stuck') }}
        </HkAlert>
        <template #footer>
          <div class="flex flex-wrap gap-2">
            <ActionButton permission="core.approval.policy.manage" variant="ghost" @click="edit(policy)">
              {{ t('common.actions.edit') }}
            </ActionButton>
            <ActionButton permission="core.approval.policy.manage" variant="ghost" @click="toggling = policy">
              {{ policy.is_active ? t('common.actions.deactivate') : t('common.actions.activate') }}
            </ActionButton>
          </div>
        </template>
      </HkCard>
    </QueryState>
    <PolicyDialog
      :open="open"
      :policy="editing"
      :subject="asked"
      @update:open="setOpen"
      @saved="saved"
      @stale="reread"
    />
    <ConfirmDialog
      v-if="toggling"
      open
      :title="t(toggling.is_active ? 'settings.approvals.off.action' : 'settings.approvals.on.action')"
      :text="t(toggling.is_active ? 'settings.approvals.off.text' : 'settings.approvals.on.text')"
      :action="t(toggling.is_active ? 'settings.approvals.off.action' : 'settings.approvals.on.action')"
      :danger="toggling.is_active"
      :run="toggle"
      @update:open="(now: boolean) => (toggling = now ? toggling : null)"
      @done="saved"
      @stale="reread"
    />
  </div>
</template>

<script setup lang="ts">
import { useApi } from '@hk/auth'
import { HkBadge, HkModal } from '@hk/ui'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import ConfirmDialog from '../../components/ConfirmDialog.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import AccountDialog from './AccountDialog.vue'
import type { Account, AccountNode } from './chart.ts'
import MoveAccountDialog from './MoveAccountDialog.vue'
import RulesDialog from './RulesDialog.vue'

/** جزئیات یک حساب و کارهایی که با آن می‌شود کرد */
const props = defineProps<{ node: AccountNode; accounts: readonly AccountNode[] }>()
const emit = defineEmits<{ close: []; add: []; changed: []; stale: [] }>()
const { t } = useI18n()
const { digits } = useFormat()
const api = useApi()
const queries = useQueryClient()

const KEY = ['ledger.account', props.node.id]
const account = useQuery({
  queryKey: KEY,
  queryFn: async ({ signal }) =>
    (await api.GET('/api/v1/ledger/accounts/{id}', { params: { path: { id: props.node.id } }, signal })).data,
})
const parentName = computed(() => props.accounts.find((item) => item.id === props.node.parent_id)?.name)
const hasChildren = computed(() => props.accounts.some((item) => item.parent_id === props.node.id))

const action = ref<'edit' | 'move' | 'rules' | 'toggle' | 'delete' | null>(null)
const question = computed(() => {
  if (action.value === 'delete') return 'delete'
  return account.data.value?.is_active === true ? 'off' : 'on'
})
async function run(key: string): Promise<unknown> {
  const row = account.data.value
  if (row === undefined) throw new Error('the account is not loaded')
  const params = { path: { id: row.id }, header: { 'If-Match': etag(row), 'Idempotency-Key': key } }
  return action.value === 'delete'
    ? api.DELETE('/api/v1/ledger/accounts/{id}', { params })
    : api.PATCH('/api/v1/ledger/accounts/{id}', { params, body: { is_active: !row.is_active } })
}
async function done(): Promise<void> {
  const deleted = action.value === 'delete'
  action.value = null
  emit('changed')
  if (deleted) emit('close')
  else await queries.invalidateQueries({ queryKey: KEY })
}
function edited(saved: Account): void {
  queries.setQueryData(KEY, saved)
  action.value = null
  emit('changed')
}
async function stale(): Promise<void> {
  action.value = null
  await queries.invalidateQueries({ queryKey: KEY })
  emit('stale')
}
</script>

<template>
  <HkModal open :title="node.name" @update:open="emit('close')">
    <QueryState :query="account">
      <div v-if="account.data.value" class="flex flex-col gap-5">
        <dl class="grid grid-cols-2 gap-4 text-sm">
          <div>
            <dt class="text-xs text-muted">{{ t('accounting.account.code') }}</dt>
            <dd>
              <bdi dir="ltr" class="num">{{ digits(account.data.value.code) }}</bdi>
            </dd>
          </div>
          <div>
            <dt class="text-xs text-muted">{{ t('accounting.account.typeLabel') }}</dt>
            <dd>{{ t(`accounting.account.type.${account.data.value.account_type}`) }}</dd>
          </div>
          <div>
            <dt class="text-xs text-muted">{{ t('accounting.account.natureLabel') }}</dt>
            <dd>{{ t(`accounting.account.nature.${account.data.value.nature}`) }}</dd>
          </div>
          <div>
            <dt class="text-xs text-muted">{{ t('accounting.account.kindLabel') }}</dt>
            <dd>{{ t(`accounting.account.kind.${account.data.value.kind}`) }}</dd>
          </div>
          <div v-if="parentName" class="col-span-2">
            <dt class="text-xs text-muted">{{ t('accounting.account.parent') }}</dt>
            <dd>{{ parentName }}</dd>
          </div>
          <div v-if="account.data.value.description" class="col-span-2">
            <dt class="text-xs text-muted">{{ t('accounting.account.description') }}</dt>
            <dd class="leading-7">{{ account.data.value.description }}</dd>
          </div>
        </dl>
        <p v-if="account.data.value.posting_policy !== 'open'" class="text-xs leading-6 text-muted">
          {{ t(`accounting.account.policy.${account.data.value.posting_policy}`) }}
        </p>
        <HkBadge v-if="!account.data.value.is_active" tone="warning" class="self-start">
          {{ t('common.inactive') }}
        </HkBadge>
        <div class="flex flex-wrap gap-2 border-t border-subtle pt-4">
          <ActionButton permission="ledger.account.manage" variant="ghost" @click="action = 'edit'">
            {{ t('common.actions.edit') }}
          </ActionButton>
          <ActionButton
            v-if="node.kind === 'group' && node.is_active"
            permission="ledger.account.manage"
            variant="ghost"
            @click="emit('add')"
          >
            {{ t('accounting.chart.addUnder') }}
          </ActionButton>
          <ActionButton
            v-if="node.kind === 'posting'"
            permission="ledger.account.manage"
            variant="ghost"
            @click="action = 'rules'"
          >
            {{ t('accounting.rules.title') }}
          </ActionButton>
          <ActionButton
            v-if="node.parent_id !== null"
            permission="ledger.account.manage"
            variant="ghost"
            @click="action = 'move'"
          >
            {{ t('accounting.move.title') }}
          </ActionButton>
          <ActionButton permission="ledger.account.manage" variant="ghost" @click="action = 'toggle'">
            {{ account.data.value.is_active ? t('common.actions.deactivate') : t('common.actions.activate') }}
          </ActionButton>
          <ActionButton
            v-if="!hasChildren"
            permission="ledger.account.manage"
            variant="danger"
            @click="action = 'delete'"
          >
            {{ t('accounting.account.delete.action') }}
          </ActionButton>
        </div>
      </div>
    </QueryState>
    <template v-if="account.data.value">
      <AccountDialog
        v-if="action === 'edit'"
        :account="account.data.value"
        :accounts="accounts"
        @close="action = null"
        @saved="edited"
        @stale="stale"
      />
      <MoveAccountDialog
        v-if="action === 'move'"
        :node="node"
        :accounts="accounts"
        @close="action = null"
        @moved="edited"
      />
      <RulesDialog v-if="action === 'rules'" :node="node" @close="action = null" @saved="done" @stale="stale" />
      <ConfirmDialog
        v-if="action === 'toggle' || action === 'delete'"
        open
        :title="t(`accounting.account.${question}.action`)"
        :text="t(`accounting.account.${question}.text`)"
        :action="t(`accounting.account.${question}.action`)"
        :danger="question !== 'on'"
        :run="run"
        @update:open="(open: boolean) => (action = open ? action : null)"
        @done="done"
        @stale="stale"
      />
    </template>
  </HkModal>
</template>

<script setup lang="ts">
import { useApi, useCompany } from '@hk/auth'
import { HkCard, HkCheckbox, HkFormField, HkInput, toast } from '@hk/ui'
import { Plus, Puzzle } from '@lucide/vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { REFERENCE } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import PageIntro from '../../components/PageIntro.vue'
import QueryState from '../../components/QueryState.vue'
import AccountBranch from './AccountBranch.vue'
import AccountDialog from './AccountDialog.vue'
import AccountPanel from './AccountPanel.vue'
import { chartKey, countAccounts, growTree, pruneTree, readTree, type AccountNode } from './chart.ts'
import ChartSetup from './ChartSetup.vue'
import ExtensionsDialog from './ExtensionsDialog.vue'

const { t } = useI18n()
const api = useApi()
const company = useCompany()
const queries = useQueryClient()
const id = company.current?.id

const tree = useQuery({
  queryKey: chartKey(id),
  queryFn: ({ signal }) => {
    if (id === undefined) throw new Error('no company')
    return readTree(api, id, signal)
  },
  staleTime: REFERENCE,
})
const search = ref('')
const inactive = ref(false)
const opened = ref<Record<string, boolean>>({})
const accounts = computed(() => tree.data.value ?? [])
const whole = computed(() => growTree(accounts.value.filter((account) => inactive.value || account.is_active)))
const branches = computed(() => pruneTree(whole.value, search.value))
/** نتیجهٔ جست‌وجو خودش باز می‌شود، مگر آن‌قدر بلند باشد که نه خواندنی است و نه گوشی ضعیف آن را زود می‌کشد */
const SHORT = 50
const searching = computed(() => search.value.trim() !== '')
const short = computed(() => countAccounts(branches.value) <= SHORT)
/** باز و بسته کردن هنگام جست‌وجو جدا می‌ماند تا بعد از آن درخت همان شکل پیش را داشته باشد */
const openedInSearch = ref<Record<string, boolean>>({})
watch(search, () => (openedInSearch.value = {}))
const isOpen = (key: string): boolean =>
  searching.value ? (openedInSearch.value[key] ?? short.value) : opened.value[key] === true
function toggle(key: string): void {
  const states = searching.value ? openedInSearch : opened
  states.value = { ...states.value, [key]: !isOpen(key) }
}

const picked = ref<string | null>(null)
const current = computed(() => accounts.value.find((account) => account.id === picked.value) ?? null)
const adding = ref<{ parent: AccountNode | null } | null>(null)
const extending = ref(false)

async function reread(): Promise<void> {
  await Promise.all([
    queries.invalidateQueries({ queryKey: chartKey(id) }),
    queries.invalidateQueries({ queryKey: ['ledger.mapping', id] }),
    queries.invalidateQueries({ queryKey: ['core.onboarding'] }),
  ])
}
async function changed(): Promise<void> {
  toast(t('common.saved'), 'success')
  await reread()
}
async function added(account: { parent_id: string | null }): Promise<void> {
  adding.value = null
  if (account.parent_id !== null) opened.value = { ...opened.value, [account.parent_id]: true }
  await changed()
}
</script>

<template>
  <div class="flex max-w-4xl flex-col gap-6">
    <QueryState :query="tree">
      <ChartSetup v-if="accounts.length === 0" @done="changed" />
      <template v-else>
        <PageIntro :text="t('accounting.chart.text')">
          <ActionButton permission="ledger.account.manage" @click="adding = { parent: null }">
            <Plus class="size-4" aria-hidden="true" />{{ t('accounting.chart.addTop') }}
          </ActionButton>
          <ActionButton permission="ledger.coa.setup" variant="ghost" @click="extending = true">
            <Puzzle class="size-4" aria-hidden="true" />{{ t('accounting.chart.extensions') }}
          </ActionButton>
        </PageIntro>
        <HkCard>
          <div class="mb-4 flex flex-wrap items-end gap-x-6 gap-y-2">
            <HkFormField :label="t('accounting.chart.search')" class="min-w-[min(14rem,100%)] flex-1">
              <HkInput v-model="search" type="search" dir="auto" autocomplete="off" />
            </HkFormField>
            <HkCheckbox v-model="inactive" :label="t('accounting.chart.showInactive')" />
          </div>
          <AccountBranch
            :branches="branches"
            :is-open="isOpen"
            @toggle="toggle"
            @pick="(account: AccountNode) => (picked = account.id)"
          />
          <p v-if="branches.length === 0" class="py-6 text-center text-sm text-muted" role="status">
            {{ t('accounting.chart.nothing') }}
          </p>
        </HkCard>
      </template>
    </QueryState>
    <AccountPanel
      v-if="current"
      :key="current.id"
      :node="current"
      :accounts="accounts"
      @close="picked = null"
      @add="adding = { parent: current }"
      @changed="changed"
      @stale="reread"
    />
    <AccountDialog
      v-if="adding"
      :parent="adding.parent"
      :accounts="accounts"
      @close="adding = null"
      @saved="added"
      @stale="reread"
    />
    <ExtensionsDialog v-model:open="extending" @done="changed" />
  </div>
</template>

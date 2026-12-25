<script setup lang="ts">
import { useApi, useCompany } from '@hk/auth'
import { HkAlert, HkBadge, HkCard, HkDataTable, HkEmptyState, HkFormField, HkInput, HkSelect, toast } from '@hk/ui'
import { Layers, Plus } from '@lucide/vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { refDebounced } from '../../composables/debounce.ts'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { at, readAll, REFERENCE, usePages } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import PageIntro from '../../components/PageIntro.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import { useNames } from '../../composables/names.ts'
import DimensionTypeDialog from './DimensionTypeDialog.vue'
import DimensionValueDialog from './DimensionValueDialog.vue'
import { isOwn, type DimensionType, type DimensionValue } from './dimensions.ts'
import MergeDialog from './MergeDialog.vue'

const { t } = useI18n()
const { digits } = useFormat()
const names = useNames()
const api = useApi()
const company = useCompany()
const queries = useQueryClient()

const types = useQuery({
  queryKey: ['ledger.dimension-types'],
  queryFn: ({ signal }) =>
    readAll(async (query) => (await api.GET('/api/v1/ledger/dimension-types', { params: { query }, signal })).data),
  staleTime: REFERENCE,
})
const wanted = ref('')
const options = computed(() =>
  [...(types.data.value ?? [])]
    .sort((a, b) => Number(isOwn(b)) - Number(isOwn(a)) || a.sort_order - b.sort_order)
    .map((type) => ({
      value: type.id,
      label: type.is_active ? type.name : t('accounting.dimensions.off', { name: type.name }),
    })),
)
const type = computed<DimensionType | undefined>(() => {
  const id = wanted.value === '' ? options.value[0]?.value : wanted.value
  return types.data.value?.find((item) => item.id === id)
})

const search = ref('')
const settled = refDebounced(search, 300)
const values = usePages<DimensionValue>({
  key: computed(() => ['ledger.dimension-values', type.value?.id, settled.value.trim()]),
  read: async (cursor, signal) => {
    if (type.value === undefined) throw new Error('no type')
    const q = settled.value.trim()
    const query = { limit: 50, ...(q === '' ? {} : { q }), ...at(cursor) }
    const params = { path: { type_id: type.value.id }, query }
    return (await api.GET('/api/v1/ledger/dimension-types/{type_id}/values', { params, signal })).data
  },
  enabled: computed(() => type.value !== undefined),
})
const columns = computed(() => [
  { key: 'code', label: t('accounting.dimensions.code') },
  { key: 'name', label: t('accounting.dimensions.name'), rowHeader: true },
  { key: 'where', label: t('accounting.dimensions.where'), wideOnly: true },
  { key: 'actions', label: t('accounting.dimensions.actions') },
])
const whereOf = (value: DimensionValue): string =>
  value.company_id === null
    ? t('accounting.dimensions.everywhere')
    : (company.companies.find(({ id }) => id === value.company_id)?.name ?? t('settings.member.otherCompany'))

const typeDialog = ref<{ type?: DimensionType } | null>(null)
const valueDialog = ref<{ value?: DimensionValue } | null>(null)
const merging = ref<DimensionValue | null>(null)

async function reread(): Promise<void> {
  typeDialog.value = null
  valueDialog.value = null
  merging.value = null
  await Promise.all([
    queries.invalidateQueries({ queryKey: ['ledger.dimension-types'] }),
    queries.invalidateQueries({ queryKey: ['ledger.dimension-values'] }),
  ])
}
async function saved(): Promise<void> {
  toast(t('common.saved'), 'success')
  await reread()
}
async function typeSaved(row: DimensionType): Promise<void> {
  await saved()
  wanted.value = row.id
}
</script>

<template>
  <div class="flex max-w-4xl flex-col gap-6">
    <PageIntro :text="t('accounting.dimensions.text')">
      <ActionButton permission="ledger.dimension.manage" variant="ghost" @click="typeDialog = {}">
        <Plus class="size-4" aria-hidden="true" />{{ t('accounting.dimensions.addType') }}
      </ActionButton>
    </PageIntro>
    <QueryState :query="types">
      <HkCard v-if="!type">
        <HkEmptyState :icon="Layers" :title="t('accounting.dimensions.noType')" />
      </HkCard>
      <template v-else>
        <div class="flex flex-wrap items-end gap-3">
          <HkFormField :label="t('accounting.dimensions.type')" class="min-w-[min(14rem,100%)] flex-1">
            <HkSelect
              :model-value="type.id as string"
              :options="options"
              @update:model-value="(id: string) => (wanted = id)"
            />
          </HkFormField>
          <ActionButton permission="ledger.dimension.manage" variant="ghost" @click="typeDialog = { type }">
            {{ t('accounting.dimensions.editType') }}
          </ActionButton>
          <ActionButton
            v-if="isOwn(type) && type.is_active"
            permission="ledger.dimension.manage"
            @click="valueDialog = {}"
          >
            <Plus class="size-4" aria-hidden="true" />{{ t('accounting.dimensions.add', { type: type.name }) }}
          </ActionButton>
        </div>
        <HkAlert v-if="!isOwn(type)" :live="false">
          {{ t('accounting.dimensions.elsewhere', { type: type.name, module: names.module(type.owner_module) }) }}
        </HkAlert>
        <HkFormField :label="t('accounting.dimensions.search')">
          <HkInput v-model="search" type="search" dir="auto" autocomplete="off" />
        </HkFormField>
        <QueryState :query="values" own-loading>
          <HkDataTable
            :columns="columns"
            :rows="values.rows.value"
            :row-key="(row) => row.id"
            :caption="type.name"
            :loading="values.isPending.value"
            :has-more="values.hasMore.value"
            :loading-more="values.loadingMore.value"
            @more="values.more()"
          >
            <template #cell-code="{ row }">
              <bdi dir="ltr" class="num">{{ digits(row.code) }}</bdi>
            </template>
            <template #cell-name="{ row }">
              {{ row.name }}
              <HkBadge v-if="row.is_group" class="ms-2">{{ t('accounting.dimensions.group') }}</HkBadge>
              <HkBadge v-if="row.merged_into_id" class="ms-2">{{ t('accounting.dimensions.merged') }}</HkBadge>
              <HkBadge v-else-if="!row.is_active" tone="warning" class="ms-2">{{ t('common.inactive') }}</HkBadge>
            </template>
            <template #cell-where="{ row }">{{ whereOf(row) }}</template>
            <template #cell-actions="{ row }">
              <span v-if="isOwn(type) && !row.merged_into_id" class="flex flex-wrap gap-1">
                <ActionButton
                  permission="ledger.dimension.manage"
                  variant="ghost"
                  @click="valueDialog = { value: row }"
                >
                  {{ t('common.actions.edit') }}
                </ActionButton>
                <ActionButton permission="ledger.dimension.manage" variant="ghost" @click="merging = row">
                  {{ t('accounting.merge.short') }}
                </ActionButton>
              </span>
            </template>
            <template #empty>
              <HkEmptyState
                :icon="Layers"
                :title="settled.trim() === '' ? t('accounting.dimensions.empty') : t('accounting.dimensions.nothing')"
              />
            </template>
          </HkDataTable>
        </QueryState>
      </template>
    </QueryState>
    <DimensionTypeDialog
      v-if="typeDialog"
      :type="typeDialog.type"
      :types="types.data.value ?? []"
      @close="typeDialog = null"
      @saved="typeSaved"
      @stale="reread"
    />
    <DimensionValueDialog
      v-if="valueDialog && type"
      :type="type"
      :value="valueDialog.value"
      @close="valueDialog = null"
      @saved="saved"
      @stale="reread"
    />
    <MergeDialog v-if="merging && type" :type="type" :loser="merging" @close="merging = null" @merged="saved" />
  </div>
</template>

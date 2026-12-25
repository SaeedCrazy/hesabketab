<script setup lang="ts">
import { useApi, useCompany } from '@hk/auth'
import { HkCard, HkFormField, HkSelect } from '@hk/ui'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { REFERENCE } from '../../app/queries.ts'
import PageIntro from '../../components/PageIntro.vue'
import QueryState from '../../components/QueryState.vue'
import { shownHere, type Place } from './setting-kinds.ts'
import SettingRow from './SettingRow.vue'

/** تنظیم‌های بخش پایه. تنظیم بخش‌های دیگر کنار صفحهٔ خود همان بخش می‌آید. */
const { t } = useI18n()
const api = useApi()
const company = useCompany()
const queries = useQueryClient()

const chosen = ref('tenant')
const places = computed(() => [
  { value: 'tenant', label: t('settings.general.place.tenant') },
  ...(company.current === null
    ? []
    : [{ value: 'company', label: t('settings.general.place.company', { name: company.current.name }) }]),
  ...company.ownBranches.map((branch) => ({
    value: branch.id,
    label: t('settings.general.place.branch', { name: branch.name }),
  })),
])
const place = computed<Place>(() => {
  if (chosen.value === 'tenant' || company.current === null) return { level: 'tenant' }
  const within = { company_id: company.current.id }
  const branch = company.ownBranches.find(({ id }) => id === chosen.value)
  return branch === undefined ? { level: 'company', ...within } : { level: 'branch', ...within, branch_id: branch.id }
})

const definitions = useQuery({
  queryKey: ['core.settings', 'definitions'],
  queryFn: async ({ signal }) => (await api.GET('/api/v1/core/settings/definitions', { signal })).data.data,
  staleTime: REFERENCE,
})
const values = useQuery({
  queryKey: computed(() => ['core.settings', 'values', place.value]),
  queryFn: async ({ signal }) => {
    const { company_id: at, branch_id: branch } = place.value
    const query = { ...(at == null ? {} : { company_id: at }), ...(branch == null ? {} : { branch_id: branch }) }
    return (await api.GET('/api/v1/core/settings', { params: { query }, signal })).data.data
  },
})
const rows = computed(() => {
  const byKey = new Map((values.data.value ?? []).map((setting) => [setting.key, setting]))
  return (definitions.data.value ?? []).flatMap((definition) => {
    const setting = byKey.get(definition.key)
    return setting !== undefined && shownHere(definition, place.value.level) ? [{ definition, setting }] : []
  })
})
const groups = computed(() =>
  (['daily', 'security'] as const)
    .map((group) => ({
      group,
      rows: rows.value.filter((row) => row.definition.key.startsWith('core.security.') === (group === 'security')),
    }))
    .filter((group) => group.rows.length > 0),
)
async function reread(): Promise<void> {
  await Promise.all([
    queries.invalidateQueries({ queryKey: ['core.settings', 'values'] }),
    queries.invalidateQueries({ queryKey: ['meta.client-config'] }), // واحد مبلغ همهٔ صفحه‌ها از این‌جا می‌آید
  ])
}
</script>

<template>
  <div class="flex max-w-3xl flex-col gap-6">
    <PageIntro :text="t('settings.general.text')" />
    <HkFormField :label="t('settings.general.where')" :hint="t('settings.general.whereHint')" class="max-w-md">
      <HkSelect v-model="chosen" :options="places" />
    </HkFormField>
    <QueryState :query="[definitions, values]">
      <HkCard v-for="part in groups" :key="part.group" :title="t(`settings.general.group.${part.group}`)">
        <div class="flex flex-col divide-y divide-subtle">
          <SettingRow
            v-for="row in part.rows"
            :key="`${chosen}|${row.definition.key}`"
            :definition="row.definition"
            :setting="row.setting"
            :place="place"
            :reread="reread"
          />
        </div>
      </HkCard>
    </QueryState>
  </div>
</template>

<script setup lang="ts">
import { useApi } from '@hk/auth'
import { HkBadge, HkDataTable } from '@hk/ui'
import { Plus } from '@lucide/vue'
import { useQuery } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import ActionButton from '../../components/ActionButton.vue'
import PageIntro from '../../components/PageIntro.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import { useNames } from '../../composables/names.ts'
import { allRoles } from './members.ts'
import NewRoleDialog from './NewRoleDialog.vue'

const { t } = useI18n()
const { digits } = useFormat()
const names = useNames()
const api = useApi()

const roles = useQuery({ queryKey: ['core.roles', 'all'], queryFn: ({ signal }) => allRoles(api, signal) })
const columns = computed(() => [
  { key: 'name', label: t('settings.roles.name'), rowHeader: true },
  { key: 'text', label: t('settings.roles.text'), wideOnly: true },
  { key: 'permission_count', label: t('settings.roles.count'), numeric: true },
])
const creating = ref(false)
</script>

<template>
  <div class="flex max-w-5xl flex-col gap-6">
    <PageIntro :text="t('settings.roles.intro')">
      <ActionButton permission="core.role.manage" @click="creating = true">
        <Plus class="size-4" aria-hidden="true" />{{ t('settings.roles.create') }}
      </ActionButton>
    </PageIntro>
    <QueryState :query="roles" own-loading>
      <HkDataTable
        :columns="columns"
        :rows="roles.data.value ?? []"
        :row-key="(row) => row.id"
        :caption="t('settings.roles.title')"
        :loading="roles.isPending.value"
      >
        <template #cell-name="{ row }">
          <RouterLink :to="`/settings/roles/${row.id}`" class="font-medium text-brand underline underline-offset-4">
            {{ names.role(row) }}
          </RouterLink>
          <HkBadge v-if="row.is_system" class="ms-2">{{ t('settings.roles.system') }}</HkBadge>
          <HkBadge v-if="!row.is_active" tone="warning" class="ms-2">{{ t('common.inactive') }}</HkBadge>
        </template>
        <template #cell-text="{ row }">{{ names.roleText(row) }}</template>
        <template #cell-permission_count="{ row }">
          {{ row.grants_all ? t('settings.roles.all') : digits(row.permission_count) }}
        </template>
      </HkDataTable>
    </QueryState>
    <NewRoleDialog v-model:open="creating" :roles="roles.data.value ?? []" />
  </div>
</template>

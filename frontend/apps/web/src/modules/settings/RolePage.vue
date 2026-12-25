<script setup lang="ts">
import type { components } from '@hk/api-client'
import { useApi, useSession } from '@hk/auth'
import { HkAlert, HkBadge, HkCard, HkFormField, HkInput, HkTextarea, toast } from '@hk/ui'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { etag, REFERENCE } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import ConfirmDialog from '../../components/ConfirmDialog.vue'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import QueryState from '../../components/QueryState.vue'
import { useDraft } from '../../composables/draft.ts'
import { useNames } from '../../composables/names.ts'
import { useRouteId } from '../../composables/route-id.ts'
import { useSubmit } from '../../composables/submit.ts'
import ConflictNotice from './ConflictNotice.vue'
import PermissionPicker from './PermissionPicker.vue'

type Role = components['schemas']['RoleOut']

const { t } = useI18n()
const names = useNames()
const api = useApi()
const session = useSession()
const router = useRouter()
const queries = useQueryClient()
const id = useRouteId()
const KEY = ['core.roles', 'one', id]

const role = useQuery({
  queryKey: KEY,
  queryFn: async ({ signal }) => (await api.GET('/api/v1/core/roles/{id}', { params: { path: { id } }, signal })).data,
})
const catalog = useQuery({
  queryKey: ['core.permissions'],
  queryFn: async ({ signal }) => (await api.GET('/api/v1/core/permissions', { signal })).data.data,
  staleTime: REFERENCE,
})
const editable = computed(
  () => role.data.value?.is_system === false && session.access.can('core.role.manage') && !session.readOnly,
)

const about = useDraft(
  () => role.data.value,
  { name: '', description: '' },
  (row) => ({ name: names.role(row), description: names.roleText(row) }),
)
const powers = useDraft(
  () => role.data.value,
  { codes: {} },
  (row) => ({ codes: Object.fromEntries(catalogOf(row).map((code) => [code, row.permissions.includes(code)])) }),
)
/** کلیدهای هر دو سو با یک ترتیب، تا روشن و خاموش کردن دوبارهٔ یک خانه «تغییر» شمرده نشود */
function catalogOf(row: Role): readonly string[] {
  return Array.from(new Set([...(catalog.data.value ?? []).map(({ code }) => code), ...row.permissions]))
}
watch(
  () => catalog.data.value,
  () => {
    if (powers.base.value !== undefined && !powers.dirty.value) powers.take(powers.base.value)
  },
)

async function saved(next: Role): Promise<void> {
  queries.setQueryData(KEY, next)
  toast(t('common.saved'), 'success')
  await queries.invalidateQueries({ queryKey: ['core.roles', 'all'] })
}
async function reread(): Promise<void> {
  const { data } = await role.refetch()
  if (data === undefined) return
  about.take(data)
  powers.take(data)
}
function headers(key: string, row: Role | undefined) {
  if (row === undefined) throw new Error('the role is not loaded')
  return { path: { id }, header: { 'If-Match': etag(row), 'Idempotency-Key': key } }
}
const saveAbout = useSubmit(
  async (key: string) =>
    (
      await api.PATCH('/api/v1/core/roles/{id}', {
        params: headers(key, about.base.value),
        body: { ...about.form.value },
      })
    ).data,
  (next) => {
    powers.rebase(next, about.base.value)
    about.take(next)
    return saved(next)
  },
)
const savePowers = useSubmit(
  async (key: string) => {
    const permissions = Object.entries(powers.form.value.codes).flatMap(([code, on]) => (on ? [code] : []))
    const { data } = await api.PUT('/api/v1/core/roles/{id}/permissions', {
      params: headers(key, powers.base.value),
      body: { permissions },
    })
    return data
  },
  (next) => {
    about.rebase(next, powers.base.value)
    powers.take(next)
    return saved(next)
  },
)

const asked = ref<'toggle' | 'delete' | null>(null)
const question = computed(() => {
  if (asked.value === 'delete') return 'delete'
  return role.data.value?.is_active === true ? 'off' : 'on'
})
async function run(key: string): Promise<Role | null> {
  if (asked.value === 'delete') {
    await api.DELETE('/api/v1/core/roles/{id}', { params: headers(key, role.data.value) })
    return null
  }
  const body = { is_active: role.data.value?.is_active !== true }
  return (await api.PATCH('/api/v1/core/roles/{id}', { params: headers(key, role.data.value), body })).data
}
async function done(next: Role | null): Promise<void> {
  if (next !== null) {
    about.rebase(next, role.data.value)
    powers.rebase(next, role.data.value)
    return saved(next)
  }
  await router.push('/settings/roles')
  queries.removeQueries({ queryKey: KEY })
  await queries.invalidateQueries({ queryKey: ['core.roles'] })
}
</script>

<template>
  <div class="flex max-w-4xl flex-col gap-6">
    <QueryState :query="role">
      <template v-if="role.data.value">
        <HkAlert v-if="role.data.value.is_system" :live="false">{{ t('settings.role.systemText') }}</HkAlert>
        <HkCard :title="names.role(role.data.value)" :subtitle="editable ? undefined : names.roleText(role.data.value)">
          <template #actions>
            <HkBadge v-if="role.data.value.is_system">{{ t('settings.roles.system') }}</HkBadge>
            <HkBadge v-if="!role.data.value.is_active" tone="warning">{{ t('common.inactive') }}</HkBadge>
          </template>
          <form v-if="editable" class="flex flex-col gap-5" novalidate @submit.prevent="saveAbout.submit()">
            <HkFormField :label="t('settings.roles.name')" :error="saveAbout.errorAt('/name')" required>
              <HkInput v-model="about.form.value.name" dir="auto" maxlength="100" autocomplete="off" />
            </HkFormField>
            <HkFormField :label="t('settings.roles.text')" :error="saveAbout.errorAt('/description')">
              <HkTextarea v-model="about.form.value.description" :rows="2" maxlength="500" />
            </HkFormField>
            <ProblemNotice
              v-if="saveAbout.problem.value"
              :problem="saveAbout.problem.value"
              :pointers="['/name', '/description']"
              @retry="reread"
            />
            <FormActions
              :label="t('common.actions.save')"
              :pending="saveAbout.pending.value"
              :slow="saveAbout.slow.value"
              :disabled="about.form.value.name.trim() === ''"
            />
          </form>
          <p v-if="role.data.value.grants_all" class="text-sm text-default">{{ t('settings.role.grantsAll') }}</p>
          <template v-if="!role.data.value.is_system" #footer>
            <div class="flex flex-wrap gap-2">
              <ActionButton permission="core.role.manage" variant="ghost" @click="asked = 'toggle'">
                {{ role.data.value.is_active ? t('common.actions.deactivate') : t('common.actions.activate') }}
              </ActionButton>
              <ActionButton permission="core.role.manage" variant="danger" @click="asked = 'delete'">
                {{ t('settings.role.delete.action') }}
              </ActionButton>
            </div>
          </template>
        </HkCard>

        <HkCard
          v-if="!role.data.value.grants_all"
          :title="t('settings.role.permissions')"
          :subtitle="t('settings.role.permissionsText')"
        >
          <QueryState :query="catalog">
            <form class="flex flex-col gap-5" @submit.prevent="powers.dirty.value && savePowers.submit()">
              <PermissionPicker
                v-model="powers.form.value.codes"
                :permissions="catalog.data.value ?? []"
                :disabled="!editable"
              />
              <ConflictNotice :conflicts="role.data.value.warnings ?? []" />
              <ProblemNotice v-if="savePowers.problem.value" :problem="savePowers.problem.value" @retry="reread" />
              <FormActions
                v-if="editable"
                :label="t('settings.role.savePermissions')"
                :pending="savePowers.pending.value"
                :slow="savePowers.slow.value"
                :disabled="!powers.dirty.value"
              />
            </form>
          </QueryState>
        </HkCard>
      </template>
    </QueryState>
    <ConfirmDialog
      v-if="asked"
      open
      :title="t(`settings.role.${question}.action`)"
      :text="t(`settings.role.${question}.text`)"
      :action="t(`settings.role.${question}.action`)"
      :danger="asked === 'delete'"
      :run="run"
      @update:open="(open: boolean) => (asked = open ? asked : null)"
      @done="done"
      @stale="reread"
    />
  </div>
</template>

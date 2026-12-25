<script setup lang="ts">
import type { components } from '@hk/api-client'
import { useApi, useCompany, useSession } from '@hk/auth'
import { HkBadge, HkCard, HkEmptyState, toast } from '@hk/ui'
import { ChevronDown, Plus, UserX } from '@lucide/vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import ConfirmDialog from '../../components/ConfirmDialog.vue'
import QueryState from '../../components/QueryState.vue'
import { useFormat } from '../../composables/format.ts'
import { useNames } from '../../composables/names.ts'
import { useRouteId } from '../../composables/route-id.ts'
import { lastDay } from '../../composables/tehran.ts'
import AssignRoleDialog from './AssignRoleDialog.vue'
import { findMember, STATUS_TONE } from './members.ts'

type Assignment = components['schemas']['RoleAssignmentOut']
type Change = 'suspend' | 'activate' | 'remove' | 'grant' | 'revoke' | 'transfer'
const BODY: Readonly<Record<Change, components['schemas']['MemberPatch']>> = {
  suspend: { status: 'suspended' },
  activate: { status: 'active' },
  remove: { status: 'removed' },
  grant: { ownership: 'grant' },
  revoke: { ownership: 'revoke' },
  transfer: { ownership: 'transfer' },
}

const { t } = useI18n()
const { date, dateTime, digits } = useFormat()
const names = useNames()
const api = useApi()
const session = useSession()
const company = useCompany()
const queries = useQueryClient()
const id = useRouteId()

const member = useQuery({
  queryKey: ['core.members', 'one', id],
  queryFn: ({ signal }) => findMember(api, id, signal),
})
const access = useQuery({
  queryKey: ['core.members', 'access', id],
  queryFn: async ({ signal }) =>
    (await api.GET('/api/v1/core/members/{id}/effective-permissions', { params: { path: { id } }, signal })).data,
  enabled: computed(() => session.access.can('core.role.read') || id === session.tenant?.membership_id),
})
const permissions = computed(() => {
  const groups = new Map<string, string[]>()
  for (const { permission } of access.data.value?.permissions ?? []) {
    const module = permission.slice(0, permission.indexOf('.'))
    groups.set(module, [...(groups.get(module) ?? []), names.permission(permission)])
  }
  return Array.from(groups, ([module, items]) => ({ module: names.module(module), items }))
})

const isMe = computed(() => id === session.tenant?.membership_id)
const changes = computed<readonly Change[]>(() => {
  const it = member.data.value
  if (!it) return []
  const owner = session.tenant?.is_owner === true
  const list: Change[] = []
  if (it.status === 'active' && !isMe.value) list.push('suspend')
  if (it.status === 'suspended') list.push('activate')
  if (it.status !== 'removed' && !isMe.value) list.push('remove')
  if (owner && it.status === 'active' && it.kind !== 'service') {
    if (!it.is_owner) list.push('grant', 'transfer')
    else if (!isMe.value) list.push('revoke')
  }
  return list
})
const asked = ref<Change | null>(null)
const revoking = ref<Assignment | null>(null)
const assigning = ref(false)

/** نقشی که «تا پایان ۱۰ مهر» داده شده همان روز را نشان می‌دهد، نه نیمه‌شب ۱۱ مهر */
function untilOf(instant: string): string {
  const day = lastDay(instant)
  return day === null
    ? t('settings.member.until', { time: dateTime(instant) })
    : t('settings.member.untilDay', { day: date(day) })
}
async function reread(): Promise<void> {
  await queries.invalidateQueries({ queryKey: ['core.members'] })
  if (isMe.value || asked.value === 'transfer') await session.load()
}
async function run(key: string) {
  if (!member.data.value || asked.value === null) throw new Error('nothing to change')
  return api.PATCH('/api/v1/core/members/{id}', {
    params: { path: { id }, header: { 'If-Match': etag(member.data.value), 'Idempotency-Key': key } },
    body: BODY[asked.value],
  })
}
async function takeRole(key: string) {
  if (revoking.value === null) throw new Error('nothing to take')
  const params = { path: { id: revoking.value.id }, header: { 'Idempotency-Key': key } }
  return api.DELETE('/api/v1/core/role-assignments/{id}', { params })
}
async function changed(): Promise<void> {
  toast(t('common.saved'), 'success')
  await reread()
}

/** محدودهٔ یک انتساب به زبان ساده. مرزی که این صفحه نامش را ندارد فقط شمرده می‌شود، پنهان نمی‌ماند. */
function placesOf(assignment: Assignment): string {
  const { company_ids: companies = [], branch_ids: branches = [], ...finer } = assignment.scopes ?? {}
  const others = Object.values(finer).reduce((sum, ids) => sum + ids.length, 0)
  const found = [
    ...companies.map(
      (one) => company.companies.find(({ id: key }) => key === one)?.name ?? t('settings.member.otherCompany'),
    ),
    ...branches.map(
      (one) => company.branches.find(({ id: key }) => key === one)?.name ?? t('settings.member.otherBranch'),
    ),
  ]
  if (others > 0) found.push(t('settings.member.otherLimits'))
  return found.length === 0 ? t('settings.member.everywhere') : found.join('، ')
}
</script>

<template>
  <div class="flex max-w-4xl flex-col gap-6">
    <QueryState :query="member">
      <HkCard v-if="!member.data.value">
        <HkEmptyState :icon="UserX" :title="t('settings.member.missing')">
          <RouterLink to="/settings/members" class="btn-ghost mt-2">{{ t('settings.members.title') }}</RouterLink>
        </HkEmptyState>
      </HkCard>
      <HkCard v-else :title="member.data.value.display_name ?? t('settings.members.noName')">
        <template #actions>
          <HkBadge v-if="member.data.value.is_owner" tone="brand">{{ t('role.owner.name') }}</HkBadge>
          <HkBadge :tone="STATUS_TONE[member.data.value.status]">
            {{ t(`settings.members.status.${member.data.value.status}`) }}
          </HkBadge>
        </template>
        <dl class="grid gap-3 text-sm sm:grid-cols-2">
          <div v-if="member.data.value.phone">
            <dt class="text-xs text-muted">{{ t('settings.members.phone') }}</dt>
            <dd>
              <bdi dir="ltr" class="num">{{ digits(member.data.value.phone ?? '') }}</bdi>
            </dd>
          </div>
          <div v-if="member.data.value.email">
            <dt class="text-xs text-muted">{{ t('profile.me.email') }}</dt>
            <dd class="break-all">
              <bdi dir="ltr">{{ member.data.value.email }}</bdi>
            </dd>
          </div>
          <div v-if="member.data.value.joined_at">
            <dt class="text-xs text-muted">{{ t('settings.members.joined') }}</dt>
            <dd class="num">{{ dateTime(member.data.value.joined_at) }}</dd>
          </div>
        </dl>
        <template v-if="changes.length > 0 && session.access.can('core.member.manage')" #footer>
          <div class="flex flex-wrap gap-2">
            <ActionButton
              v-for="change in changes"
              :key="change"
              permission="core.member.manage"
              :variant="change === 'remove' ? 'danger' : 'ghost'"
              @click="asked = change"
            >
              {{ t(`settings.member.${change}.action`) }}
            </ActionButton>
          </div>
        </template>
      </HkCard>
    </QueryState>

    <HkCard
      v-if="member.data.value && access.isEnabled.value"
      :title="t('settings.member.roles')"
      :subtitle="member.data.value.is_owner ? t('settings.member.ownerRoles') : t('settings.member.rolesText')"
    >
      <template #actions>
        <ActionButton
          v-if="member.data.value.status !== 'removed'"
          permission="core.role.assign"
          variant="ghost"
          @click="assigning = true"
        >
          <Plus class="size-4" aria-hidden="true" />{{ t('settings.member.addRole') }}
        </ActionButton>
      </template>
      <QueryState :query="access">
        <ul class="flex flex-col divide-y divide-subtle">
          <li
            v-for="item in access.data.value?.assignments ?? []"
            :key="item.id"
            class="flex flex-wrap items-center gap-3 py-3"
          >
            <div class="min-w-0 flex-1">
              <p class="text-sm font-medium text-default">
                {{ names.role({ code: item.role_code, name: item.role_name }) }}
                <HkBadge v-if="!item.in_force" tone="warning" class="ms-2">
                  {{ t('settings.member.notInForce') }}
                </HkBadge>
              </p>
              <p class="text-xs leading-6 text-muted">
                {{ placesOf(item) }}
                <span v-if="item.valid_to" class="num">· {{ untilOf(item.valid_to) }}</span>
              </p>
            </div>
            <ActionButton permission="core.role.assign" variant="ghost" @click="revoking = item">
              {{ t('settings.member.takeRole.action') }}
            </ActionButton>
          </li>
        </ul>
        <p v-if="access.data.value?.assignments.length === 0" class="text-sm text-muted">
          {{ t('settings.member.noRoles') }}
        </p>
      </QueryState>
    </HkCard>

    <HkCard
      v-if="permissions.length > 0"
      :title="t('settings.member.permissions')"
      :subtitle="t('settings.member.permissionsText')"
    >
      <details v-for="group in permissions" :key="group.module" class="group border-t border-subtle first:border-t-0">
        <summary class="flex min-h-11 cursor-pointer items-center gap-2 py-2 text-sm font-medium text-default">
          <ChevronDown class="size-4 group-open:rotate-180" aria-hidden="true" />{{ group.module }}
        </summary>
        <ul class="list-disc pb-3 ps-10 text-sm leading-7 text-secondary">
          <li v-for="item in group.items" :key="item">{{ item }}</li>
        </ul>
      </details>
    </HkCard>

    <AssignRoleDialog v-model:open="assigning" :member-id="id" @assigned="reread" />
    <ConfirmDialog
      v-if="asked"
      open
      :title="t(`settings.member.${asked}.action`)"
      :text="t(`settings.member.${asked}.text`)"
      :action="t(`settings.member.${asked}.action`)"
      :danger="asked === 'remove'"
      :run="run"
      @update:open="(open: boolean) => (asked = open ? asked : null)"
      @done="changed"
      @stale="reread"
    />
    <ConfirmDialog
      v-if="revoking"
      open
      :title="t('settings.member.takeRole.action')"
      :text="t('settings.member.takeRole.text')"
      :action="t('settings.member.takeRole.action')"
      danger
      :run="takeRole"
      @update:open="(open: boolean) => (revoking = open ? revoking : null)"
      @done="changed"
    />
  </div>
</template>

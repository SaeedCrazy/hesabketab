import type { components } from '@hk/api-client'
import { Access, useApi, useSession, type HkApi } from '@hk/auth'
import { useQuery } from '@tanstack/vue-query'
import { computed, type ComputedRef } from 'vue'
import { REFERENCE } from '../../app/queries.ts'
import { allMembers, type RoleSummary } from './members.ts'
import type { Policy, PolicyStep } from './policies.ts'

type Powers = components['schemas']['EffectivePermissionsOut']

/** تأییدکننده دو چیز لازم دارد: در مرحلهٔ سیاست باشد، و این مجوز را داشته باشد (`Step.accepts` در سرور) */
export const DECIDE = 'core.approval.request.decide'

/** بیش از این، پرسیدن دسترسی تک‌تک عضوها صفحه را کند می‌کند و پاسخ «نمی‌دانیم» است */
const PEOPLE = 30

/** نقش‌هایی که مجوز تأیید کردن دارند. نقش مالک همهٔ مجوزها را دارد. */
export async function decidingRoles(
  api: HkApi,
  roles: readonly RoleSummary[],
  signal: AbortSignal,
): Promise<ReadonlySet<string>> {
  const found = await Promise.all(
    roles.map(async (role) => {
      if (role.grants_all) return true
      if (!role.is_active || role.permission_count === 0) return false
      const { data } = await api.GET('/api/v1/core/roles/{id}', { params: { path: { id: role.id } }, signal })
      return data.permissions.includes(DECIDE)
    }),
  )
  return new Set(roles.filter((_, index) => found[index]).map((role) => role.id))
}

export interface Person {
  readonly user: string
  readonly powers: Powers
}

function accepts(step: PolicyStep, { user, powers }: Person, company: string): boolean {
  const access = new Access(powers.permissions)
  if (!access.can(DECIDE, { company })) return false
  switch (step.approver_kind) {
    case 'user':
      return step.user_id === user
    case 'permission':
      return access.can(step.permission ?? '', { company })
    case 'role':
      return powers.assignments.some(
        ({ role_id: id, in_force: now, scopes }) =>
          now &&
          id === step.role_id &&
          ((scopes?.company_ids ?? []).length === 0 || scopes?.company_ids?.includes(company as never)),
      )
  }
}

/**
 * آیا کسانی که امروز نقش دارند می‌توانند درخواست را تا آخر تأیید کنند؟ همان حساب `unfillable_step` سرور: با «هر مرحله نفر دیگری»،
 * یک نفر فقط یک جا می‌نشیند.
 */
export function canFinish(policy: Policy, people: readonly Person[], requester: string, company: string): boolean {
  const seated = new Map<string, number>()
  const slots: string[][] = policy.steps.flatMap((step, index) => {
    const eligible = people
      .filter((person) => accepts(step, person, company) && !(policy.enforce_sod && person.user === requester))
      .map(({ user }) => (policy.distinct_approvers ? user : `${user}|${String(index)}`))
    return Array.from({ length: step.min_approvals }, () => eligible)
  })
  function seat(slot: number, tried: Set<string>): boolean {
    for (const person of slots[slot] ?? []) {
      if (tried.has(person)) continue
      tried.add(person)
      const other = seated.get(person)
      if (other === undefined || seat(other, tried)) {
        seated.set(person, slot)
        return true
      }
    }
    return false
  }
  return slots.every((_, slot) => seat(slot, new Set()))
}

/** سیاستی که سرور برای یک شرکت برمی‌دارد: اولویت بالاتر، سپس سیاست خود شرکت، سپس تازه‌تر */
export function policyFor(policies: readonly Policy[], company: string): Policy | undefined {
  const here = policies.filter(
    (policy) => policy.is_active && (policy.company_id === null || policy.company_id === company),
  )
  const [first] = here.sort(
    (a, b) =>
      b.priority - a.priority ||
      Number(a.company_id === null) - Number(b.company_id === null) ||
      b.created_at.localeCompare(a.created_at),
  )
  return first
}

export type Readiness = 'ready' | 'stuck' | 'unknown'

/**
 * پیش از کاری که برگشت ندارد (قفل کردن دوره) گفته می‌شود که تأییدکننده‌ای هست یا نه. API چنین پرسشی ندارد، پس از دسترسی عضوها حساب
 * می‌شود؛ کسی که عضوها را نمی‌بیند و کسب‌وکار پرعضو پاسخ `unknown` می‌گیرند.
 */
export function useReadiness(): ComputedRef<(policy: Policy, company: string) => Readiness> {
  const api = useApi()
  const session = useSession()
  const people = useQuery({
    queryKey: ['core.members', 'powers'],
    queryFn: async ({ signal }): Promise<readonly Person[] | null> => {
      const members = await allMembers(api, signal, PEOPLE)
      if (members === null) return null
      const real = members.filter((member) => member.kind !== 'service' && member.user_id !== null)
      return Promise.all(
        real.map(async (member) => {
          const params = { path: { id: member.id } }
          const { data } = await api.GET('/api/v1/core/members/{id}/effective-permissions', { params, signal })
          return { user: member.user_id ?? '', powers: data }
        }),
      )
    },
    staleTime: REFERENCE,
    enabled: computed(() => session.access.can('core.member.read') && session.access.can('core.role.read')),
  })
  return computed(() => (policy, company) => {
    const known = people.data.value
    if (known == null) return 'unknown'
    return canFinish(policy, known, session.me?.id ?? '', company) ? 'ready' : 'stuck'
  })
}

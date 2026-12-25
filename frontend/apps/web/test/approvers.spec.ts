import { access, aPage, COMPANY, FakeServer, type FakeCall } from '@hk/test-utils'
import { flushPromises } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'
import { canFinish, DECIDE, decidingRoles, policyFor, type Person } from '../src/modules/settings/approvers.ts'
import type { RoleSummary } from '../src/modules/settings/members.ts'
import type { Policy, PolicyStep } from '../src/modules/settings/policies.ts'
import PolicyDialog from '../src/modules/settings/PolicyDialog.vue'
import { createTestApp, open } from './support/app.ts'

const OTHER = '0190a000-0000-7000-8000-0000000000c2'
const step = (changes: object): PolicyStep => ({ min_approvals: 1, ...changes }) as PolicyStep
const byRole = (id: string, count = 1) => step({ approver_kind: 'role', role_id: id, min_approvals: count })
const byUser = (id: string) => step({ approver_kind: 'user', user_id: id })
const rule = (steps: PolicyStep[], changes = {}): Policy =>
  ({
    id: 'p',
    steps,
    distinct_approvers: true,
    enforce_sod: true,
    is_active: true,
    company_id: null,
    priority: 100,
    created_at: '2026-01-01T00:00:00Z',
    ...changes,
  }) as unknown as Policy
/** نفری با چند نقش؛ `limits` شرکت‌هایی است که مجوز و نقشش در آن‌ها کار می‌کند */
const person = (user: string, roles: string[], permissions: string[] = [DECIDE], limits: string[] = []): Person => {
  const scopes = limits.length === 0 ? null : { company_ids: limits, branch_ids: [] }
  const powers = access(Object.fromEntries(permissions.map((one) => [one, scopes && [scopes]])) as never)
  return {
    user,
    powers: {
      ...powers,
      assignments: roles.map((id) => ({ role_id: id, in_force: true, scopes })) as never,
    },
  }
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('who can finish an approval (INV-APR-03, the same count as the server)', () => {
  const finish = (policy: Policy, people: Person[], requester = 'me') => canFinish(policy, people, requester, COMPANY)

  it('needs the role of the step and also the permission to decide', () => {
    const policy = rule([byRole('manager')])
    expect(finish(policy, [person('a', ['manager'])])).toBe(true)
    expect(finish(policy, [person('a', ['manager'], [])])).toBe(false)
    expect(finish(policy, [person('a', ['seller'])])).toBe(false)
    expect(finish(rule([byUser('a')]), [person('a', [])])).toBe(true)
    expect(finish(rule([byUser('a')]), [person('a', [], [])])).toBe(false)
  })
  it('nobody approves their own request unless the rule allows it', () => {
    const mine = [person('me', ['manager'])]
    expect(finish(rule([byRole('manager')]), mine)).toBe(false)
    expect(finish(rule([byRole('manager')], { enforce_sod: false }), mine)).toBe(true)
  })
  it('a role that is only for another company does not help in this one', () => {
    expect(finish(rule([byRole('manager')]), [person('a', ['manager'], [DECIDE], [OTHER])])).toBe(false)
    expect(finish(rule([byRole('manager')]), [person('a', ['manager'], [DECIDE], [COMPANY])])).toBe(true)
  })
  it('with "a different person at each step" one person sits in one place, and seats are swapped when needed', () => {
    const [a, b] = [person('a', ['manager', 'clerk']), person('b', ['manager'])]
    const two = rule([byRole('manager'), byRole('clerk')])
    expect(finish(two, [a])).toBe(false)
    expect(finish(rule([byRole('manager'), byRole('clerk')], { distinct_approvers: false }), [a])).toBe(true)
    // a نخست جای مدیر را می‌گیرد، ولی فقط او می‌تواند جای دوم بنشیند
    expect(finish(two, [a, b])).toBe(true)
    expect(finish(rule([byRole('manager', 3)]), [a, b])).toBe(false)
    expect(finish(rule([byRole('manager', 2)]), [a, b])).toBe(true)
  })
  it('finds the rule the server would use: priority, then the company, then the newest', () => {
    const rows = [
      rule([], { id: 'all' }),
      rule([], { id: 'other', company_id: OTHER, priority: 500 }),
      rule([], { id: 'off', priority: 900, is_active: false }),
      rule([], { id: 'old', company_id: COMPANY }),
      rule([], { id: 'new', company_id: COMPANY, created_at: '2026-02-01T00:00:00Z' }),
    ]
    expect(policyFor(rows, COMPANY)?.id).toBe('new')
    expect(policyFor([...rows, rule([], { id: 'first', priority: 200 })], COMPANY)?.id).toBe('first')
    expect(policyFor([], COMPANY)).toBeUndefined()
  })
  it('knows which roles may decide; the owner role always may', async () => {
    const roles = [
      { id: 'owner', grants_all: true, is_active: true, permission_count: 0 },
      { id: 'manager', grants_all: false, is_active: true, permission_count: 2 },
      { id: 'seller', grants_all: false, is_active: true, permission_count: 1 },
      { id: 'empty', grants_all: false, is_active: true, permission_count: 0 },
    ] as RoleSummary[]
    const server = new FakeServer().on('GET /core/roles/:id', ({ params }: FakeCall) => ({
      permissions: params.id === 'manager' ? ['x.y', DECIDE] : ['x.y'],
    }))
    const { api } = await createTestApp({ server })
    expect([...(await decidingRoles(api, roles, new AbortController().signal))]).toEqual(['owner', 'manager'])
    expect(server.calls.some(({ path }) => path === '/core/roles/empty')).toBe(false)
  })
})

describe('PolicyDialog offers only people who can approve', () => {
  const role = (id: string) => ({
    id,
    code: id,
    name: id,
    is_system: false,
    is_active: true,
    grants_all: false,
    description: null,
    permission_count: 1,
    row_version: 1,
  })
  const member = (id: string) => ({ id, user_id: `u-${id}`, display_name: id, kind: 'human', status: 'active' })
  const permissions = ['core.role.read', 'core.member.read', 'core.approval.policy.manage']
  async function dialog(policy: unknown = null) {
    const server = new FakeServer()
      .on('GET /core/roles', ({ query }: FakeCall) =>
        query.get('cursor') === null ? aPage([role('مدیر')], 'next') : aPage([role('فروشنده')]),
      )
      .on('GET /core/roles/:id', ({ params }: FakeCall) => ({
        permissions: decodeURIComponent(params.id ?? '') === 'مدیر' ? [DECIDE] : ['core.member.read'],
      }))
      .on('GET /core/members', aPage([member('سارا'), member('رضا')]))
      .on('GET /core/members/:id/effective-permissions', ({ params }: FakeCall) => {
        const id = decodeURIComponent(params.id ?? '')
        if (id === 'سارا') return access([DECIDE])
        return id === 'رضا' ? access([]) : access(permissions)
      })
      .on('POST /core/approval-policies', {})
      .on('PATCH /core/approval-policies/:id', {})
    const page = await open(PolicyDialog, { server, props: { open: false, policy } })
    await page.view.setProps({ open: true })
    await flushPromises()
    await flushPromises()
    return { ...page, server }
  }

  it('a role that may not decide is not offered', async () => {
    const { view } = await dialog()
    const offered = view.findAll('option').map((one) => (one.element as HTMLOptionElement).value)
    expect(offered).toContain('role:مدیر')
    expect(offered).not.toContain('role:فروشنده')
    expect(offered).toContain('user:u-سارا')
  })
  it('a person without the permission is refused at the save, with the reason at the step', async () => {
    const { server, field, send, text } = await dialog()
    await field('مرحلهٔ ۱').setValue('user:u-رضا')
    await send()
    expect(server.called('POST /core/approval-policies')).toHaveLength(0)
    expect(text()).toContain('درخواست‌ها بی‌پاسخ می‌ماند')
    await field('مرحلهٔ ۱').setValue('user:u-سارا')
    await send()
    expect(server.called('POST /core/approval-policies')).toHaveLength(1)
  })
  it('an old rule keeps showing its role, says what is wrong with it and is not saved like that', async () => {
    const old = rule([byRole('فروشنده')], { name: 'قدیمی', subject_type: 'ledger.fiscal_period', row_version: 1 })
    const { server, field, send, text } = await dialog(old)
    expect(field('مرحلهٔ ۱').element.value).toBe('role:فروشنده')
    expect(text()).toContain('درخواست‌ها بی‌پاسخ می‌ماند')
    await send()
    expect(server.calls.filter(({ method }) => method === 'PATCH')).toEqual([])
  })
  it('INV-FE-02: a limit below zero would mean "every voucher" and is refused', async () => {
    const { server, field, send, text } = await dialog(null)
    await field('برای چه کاری؟').setValue('ledger.journal')
    await field('مرحلهٔ ۱').setValue('role:مدیر')
    const from = field('از چه مبلغی به بالا؟ (اختیاری)')
    await from.setValue('-۱۰۰۰')
    await from.trigger('blur')
    await send()
    expect(server.called('POST /core/approval-policies')).toHaveLength(0)
    expect(text()).toContain('مبلغ نمی‌تواند منفی باشد')
  })
})

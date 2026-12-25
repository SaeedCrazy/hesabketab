import type { components } from '@hk/api-client'
import type { IsoDate } from '@hk/jalali'
import { useSession } from '@hk/auth'
import { access, aMe, aPage, FakeServer, problem, TENANT, type FakeCall } from '@hk/test-utils'
import { clearToasts } from '@hk/ui'
import { flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest'
import { followForms } from '../src/app/forms.ts'
import { lastDay, tehranDay } from '../src/composables/tehran.ts'
import AccountDialog from '../src/modules/accounting/AccountDialog.vue'
import type { Account, AccountNode } from '../src/modules/accounting/chart.ts'
import DimensionValueDialog from '../src/modules/accounting/DimensionValueDialog.vue'
import MoveAccountDialog from '../src/modules/accounting/MoveAccountDialog.vue'
import NotificationPreferencesPage from '../src/modules/profile/NotificationPreferencesPage.vue'
import ProfilePage from '../src/modules/profile/ProfilePage.vue'
import SessionsPage from '../src/modules/profile/SessionsPage.vue'
import CompaniesPage from '../src/modules/settings/CompaniesPage.vue'
import ExportPage from '../src/modules/settings/ExportPage.vue'
import GeneralPage from '../src/modules/settings/GeneralPage.vue'
import InviteDialog from '../src/modules/settings/InviteDialog.vue'
import MemberPage from '../src/modules/settings/MemberPage.vue'
import type { Member } from '../src/modules/settings/members.ts'
import { shownHere, type Definition } from '../src/modules/settings/setting-kinds.ts'
import { routes } from '../src/router/index.ts'
import { open } from './support/app.ts'

let assign: MockInstance<Location['assign']>
beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  assign = vi.spyOn(location, 'assign').mockImplementation(() => undefined)
})
afterEach(() => {
  document.body.innerHTML = ''
  clearToasts()
  vi.restoreAllMocks()
  vi.useRealTimers()
})
/** نام مسیرها برای سربرگ‌های صفحه، بی خود صفحه‌ها */
const named = routes.map((route) => ({ ...route, component: { render: () => null } })) as never
const stale = () => problem(412, 'core.precondition.failed')
const role = (id: string, code: string, extra = {}) => ({
  id,
  code,
  name: code,
  is_system: true,
  is_active: true,
  grants_all: false,
  description: null,
  permission_count: 1,
  row_version: 1,
  ...extra,
})

describe('a form belongs to the version it was filled from (INV-API-04)', () => {
  it('ProfilePage: a session read again in the background neither changes the form nor its version', async () => {
    let me = aMe()
    const server = new FakeServer().on('GET /me', () => me).on('PATCH /me', stale())
    const { field, send, press, text } = await open(ProfilePage, { server, routes: named })
    await field('نام').setValue('نام تازهٔ من')
    me = aMe({ display_name: 'نام از زبانهٔ دیگر', row_version: 2 })
    await useSession().load()
    await flushPromises()
    expect(field('نام').element.value).toBe('نام تازهٔ من')
    await send()
    expect(server.called('PATCH /me')[0]?.headers.get('If-Match')).toBe('"1"')
    expect(text()).toContain('کس دیگری')
    await press('خواندن نسخهٔ تازه')
    expect(field('نام').element.value).toBe('نام از زبانهٔ دیگر')
    expect(text()).not.toContain('کس دیگری')
  })

  const account = (changes = {}) =>
    ({
      id: 'a1',
      code: '1101',
      name: 'صندوق',
      kind: 'posting',
      account_type: 'asset',
      nature: 'debit',
      currency_policy: 'base_only',
      description: null,
      tags: [],
      row_version: 3,
      ...changes,
    }) as unknown as Account
  it('AccountDialog: sends only what changed, with the version the form was filled from', async () => {
    const server = new FakeServer().on('PATCH /ledger/accounts/:id', ({ body }: FakeCall) => ({
      ...account(),
      ...(body as object),
    }))
    const props = { account: account(), accounts: [] }
    const { view, field, send } = await open(AccountDialog, { server, props })
    await field('نام حساب').setValue('صندوق فروشگاه')
    // خواندن دوبارهٔ پس‌زمینه: کس دیگری ماهیت را عوض کرده است
    await view.setProps({ account: account({ nature: 'credit', row_version: 4 }) })
    await send()
    const [call] = server.called('PATCH /ledger/accounts/a1')
    expect(call?.headers.get('If-Match')).toBe('"3"') // پس سرور ۴۱۲ می‌دهد و تغییر دیگری پنهان نمی‌شود
    expect(call?.body).toEqual({ name: 'صندوق فروشگاه' })
    expect(view.emitted('saved')).toHaveLength(1)
  })
  it('AccountDialog: nothing changed means nothing is sent', async () => {
    const server = new FakeServer()
    const { view, send } = await open(AccountDialog, { server, props: { account: account(), accounts: [] } })
    await send()
    expect(server.calls.filter(({ method }) => method === 'PATCH')).toEqual([])
    expect(view.emitted('saved')).toHaveLength(1)
  })

  it('NotificationPreferencesPage: a choice that is not saved yet survives a reread', async () => {
    const row = (category: string, enabled: boolean, extra = {}) => ({
      category,
      channel: 'sms',
      enabled,
      mandatory: false,
      ...extra,
    })
    let rows = [row('approvals', true), row('system', true), row('security', true, { mandatory: true })]
    const server = new FakeServer()
      .on('GET /core/notification-preferences', () => ({ data: rows }))
      .on('PUT /core/notification-preferences', ({ body }: FakeCall) => {
        const sent = (body as { data: { category: string; enabled: boolean }[] }).data
        rows = rows.map((one) => ({ ...one, ...sent.find(({ category }) => category === one.category) }))
        return { data: rows }
      })
    const { view, send, queries } = await open(NotificationPreferencesPage, { server, routes: named })
    const boxes = () => view.findAll('input[type="checkbox"]').map((box) => (box.element as HTMLInputElement).checked)
    await view.findAll('input[type="checkbox"]')[0]?.setValue(false)
    rows = [row('approvals', true), row('system', false), row('security', true, { mandatory: true })]
    await queries.refetchQueries()
    await flushPromises()
    expect(boxes()).toEqual([false, false, true])
    await send()
    expect(server.called('PUT /core/notification-preferences')[0]?.body).toEqual({
      data: [{ category: 'approvals', channel: 'sms', enabled: false }],
    })
    expect(boxes()).toEqual([false, false, true])
  })
})

describe('DimensionValueDialog', () => {
  const TYPE = { id: 't1', name: 'پروژه', code: 'project', is_hierarchical: true } as never
  const group = (id: string, is_active = true) => ({ id, code: id, name: `گروه ${id}`, is_active, parent_id: null })
  const value = { id: 'v1', code: '1', name: 'پروژهٔ ۱', parent_id: 'g9', is_active: true, row_version: 1 } as never
  const patch = 'PATCH /ledger/dimension-values/v1'

  it('renaming a value never takes it out of its group, whatever happened to the list of groups', async () => {
    const lists = [
      () => problem(503, 'core.internal.unavailable'),
      ({ query }: FakeCall) =>
        query.get('cursor') === null ? aPage([group('g1')], 'next') : aPage([group('g9', false), group('g8', false)]),
    ]
    for (const list of lists) {
      const server = new FakeServer().on('GET /ledger/dimension-types/:id/values', list).on(patch, {})
      const { view, field, send } = await open(DimensionValueDialog, { server, props: { type: TYPE, value } })
      await field('نام').setValue('پروژهٔ یک')
      await send()
      expect(server.called(patch)[0]?.body).toEqual({ code: '1', name: 'پروژهٔ یک' })
      view.unmount()
    }
  })
  it('shows its switched-off group, offers no other one that is off, and can take the value out of it', async () => {
    const server = new FakeServer()
      .on('GET /ledger/dimension-types/:id/values', aPage([group('g1'), group('g9', false), group('g8', false)]))
      .on(patch, {})
    const { view, field, send } = await open(DimensionValueDialog, { server, props: { type: TYPE, value } })
    const parent = field('زیر گروه (اختیاری)')
    expect(parent.element.value).toBe('گروه g9')
    await parent.trigger('focus')
    await parent.setValue('گروه')
    expect(view.findAll('[role="option"]').map((one) => one.text())).toEqual(['گروه g1', 'گروه g9'])
    await parent.setValue('')
    await parent.trigger('blur')
    await send()
    expect(server.called(patch)[0]?.body).toMatchObject({ parent_id: null })
  })
})

describe('MoveAccountDialog', () => {
  const node = (id: string, level: number, parent: string | null, extra = {}) =>
    ({
      id,
      code: id,
      name: `حساب ${id}`,
      level,
      parent_id: parent,
      kind: 'group',
      account_type: 'asset',
      is_active: true,
      ...extra,
    }) as unknown as AccountNode
  const CHART = [
    node('1', 1, null),
    node('11', 2, '1'),
    node('12', 2, '1'),
    node('13', 2, '1', { is_active: false }),
    node('21', 2, null, { account_type: 'liability' }),
    node('1101', 3, '11', { kind: 'posting' }),
    node('1102', 3, '11'),
  ]
  it('offers only the groups the server accepts: one level above, same type, in use', async () => {
    const cash = CHART[5]
    const { view, field } = await open(MoveAccountDialog, { props: { node: cash, accounts: CHART } })
    const target = field('گروه تازه')
    await target.trigger('focus')
    await target.setValue('حساب')
    expect(view.findAll('[role="option"]').map((one) => one.text())).toEqual(['۱۲ حساب 12'])
  })
  it('says what to do when there is no such group', async () => {
    const props = { node: CHART[1], accounts: CHART }
    const { button, text } = await open(MoveAccountDialog, { props })
    expect(text()).toContain('نخست گروه مقصد را بسازید')
    expect(
      button('جابه‌جا کن').attributes('disabled') ?? button('جابه‌جا کن').attributes('aria-disabled'),
    ).toBeDefined()
  })
})

describe('GeneralPage', () => {
  const KEY = 'core.security.session_idle_s'
  const definition = {
    key: KEY,
    module: 'core',
    value_type: 'integer',
    default_value: 1800,
    enum_values: null,
    min_value: '300',
    max_value: '43200',
    allowed_levels: ['tenant'],
    is_deprecated: false,
    write_permission: 'core.setting.manage',
  }
  const setting = (minutes: number, version: number) => ({
    key: KEY,
    value: minutes * 60,
    source: 'tenant',
    platform_cap: null,
    stored: [{ level: 'tenant', company_id: null, branch_id: null, value: minutes * 60, row_version: version }],
  })
  it('after "somebody else changed it", the new version is shown and the next save works', async () => {
    let now = setting(30, 1)
    const server = new FakeServer()
      .on('GET /core/settings/definitions', aPage([definition]))
      .on('GET /core/settings', () => aPage([now]))
      .on('PUT /core/settings/:key', ({ headers, body }: FakeCall) => {
        const { row_version: version } = now.stored[0] ?? { row_version: 0 }
        if (headers.get('If-Match') !== `"${String(version)}"`) return stale()
        now = setting((body as { value: number }).value / 60, version + 1)
        return { ...now.stored[0] }
      })
      .on('GET /me/companies', aPage([]))
      .on('GET /me/branches', aPage([]))
    const { field, send, press, text } = await open(GeneralPage, {
      server,
      permissions: ['core.setting.read', 'core.setting.manage'],
    })
    const minutes = () => field('به دقیقه')
    await minutes().setValue('۴۵')
    now = setting(60, 2)
    await send()
    expect(text()).toContain('کس دیگری')
    await press('خواندن نسخهٔ تازه')
    expect(minutes().element.value).toBe('۶۰')
    expect(text()).not.toContain('کس دیگری')
    await minutes().setValue('۴۵')
    await send()
    expect(server.called(`PUT /core/settings/${KEY}`).at(-1)?.headers.get('If-Match')).toBe('"2"')
    expect(now.value).toBe(45 * 60)
    expect(text()).not.toContain('کس دیگری')
  })
  it('the unit of amounts is offered only where it is really used: for the whole business', () => {
    const unit = {
      key: 'core.amount_display_unit',
      module: 'core',
      is_deprecated: false,
      allowed_levels: ['tenant', 'company'],
    } as unknown as Definition
    expect(shownHere(unit, 'tenant')).toBe(true)
    expect(shownHere(unit, 'company')).toBe(false)
  })
})

describe('InviteDialog: again', () => {
  const member = { display_name: 'سارا', phone: '09001112233', contact_masked: false } as unknown as Member
  it('chooses no role by itself, says that the earlier roles are gone and asks for one', async () => {
    const server = new FakeServer()
      .on('GET /core/roles', aPage([role('1', 'member'), role('2', 'seller')]))
      .on('POST /core/members/invitations', { member: {}, warnings: [] })
    const { view, send, text } = await open(InviteDialog, { server, props: { open: false, again: member } })
    await view.setProps({ open: true })
    await flushPromises()
    const boxes = view.findAll('input[type="checkbox"]')
    expect(boxes.map((box) => (box.element as HTMLInputElement).checked)).toEqual([false, false])
    expect(text()).toContain('نقش‌های بار پیش نمی‌ماند')
    await send()
    expect(server.called('POST /core/members/invitations')).toHaveLength(0)
    expect(text()).toContain('دست‌کم یک نقش انتخاب کنید')
    await boxes[1]?.setValue(true)
    await send()
    expect(server.called('POST /core/members/invitations')[0]?.body).toMatchObject({ role_ids: ['2'] })
  })
  it('an answer that comes after the window was closed does not show up in the next invitation', async () => {
    let answer: (value: object) => void = () => undefined
    const server = new FakeServer()
      .on('GET /core/roles', aPage([role('1', 'member')]))
      .on('POST /core/members/invitations', () => new Promise<object>((resolve) => (answer = resolve)))
    const { view, field, send } = await open(InviteDialog, { server, props: { open: false } })
    await view.setProps({ open: true })
    await flushPromises()
    await field('نام').setValue('سارا')
    await field('شمارهٔ موبایل').setValue('09001112233')
    await send()
    await view.setProps({ open: false })
    await view.setProps({ open: true })
    await field('نام').setValue('مریم')
    answer({ member: {}, warnings: [] })
    await flushPromises()
    expect(field('نام').element.value).toBe('مریم')
    expect(view.emitted('invited')).toBeUndefined()
  })
})

describe('CompaniesPage: what is wrong is said at the field', () => {
  it('tells the shape of the numbers before, and shows a taken code at the code', async () => {
    const server = new FakeServer()
      .on('GET /me/companies', aPage([]))
      .on('GET /me/branches', aPage([]))
      .on('GET /core/companies', aPage([]))
      .on('GET /core/branches', aPage([]))
      .on('POST /core/companies', problem(409, 'core.company.code_taken'))
    const { view, press, field, send } = await open(CompaniesPage, { server, permissions: ['core.company.manage'] })
    const stop = followForms() // در برنامه کار App.vue است
    Element.prototype.scrollIntoView = vi.fn()
    await press('ساخت شرکت')
    expect(view.get('[role="dialog"]').text()).toContain('۱۱ رقم')
    await field('نام شرکت').setValue('کارگاه')
    await send()
    const code = field('کد کوتاه')
    expect(code.attributes('aria-invalid')).toBe('true')
    const described = code.attributes('aria-describedby')?.split(' ') ?? []
    expect(described.map((id) => document.getElementById(id)?.textContent).join()).toContain('کد دیگری بنویسید')
    expect(document.activeElement).toBe(code.element)
    stop()
  })
})

describe('the last day of a role', () => {
  it('midnight in Tehran is the end of the day before; any other time stays a time', () => {
    expect(lastDay('2026-10-02T20:30:00Z')).toBe('2026-10-02') // ۱۱ مهر ۰۰:۰۰ به وقت تهران
    expect(lastDay('2026-10-03T00:00:00+03:30')).toBe('2026-10-02')
    expect(lastDay('2026-10-02T20:31:00Z')).toBeNull()
    expect(tehranDay('2026-12-24T20:29:59Z')).toBe('2026-12-24')
    expect(tehranDay('2026-12-24T20:30:00Z')).toBe('2026-12-25' as IsoDate)
  })
  it('MemberPage says the same day the user chose', async () => {
    const id = '0190a000-0000-7000-8000-0000000000a9'
    const assignment = {
      id: 'x',
      role_id: '2',
      role_code: 'seller',
      role_name: 'seller',
      valid_from: '2026-01-01T00:00:00Z',
      valid_to: '2026-10-03T00:00:00+03:30',
      in_force: true,
      scopes: null,
      reason: null,
      row_version: 1,
    }
    const server = new FakeServer()
      .on('GET /me/companies', aPage([]))
      .on('GET /me/branches', aPage([]))
      .on('GET /core/roles', aPage([role('2', 'seller')]))
      .on('GET /core/members', aPage([{ id, display_name: 'سارا', status: 'active', kind: 'human', phone: null }]))
      .on('GET /core/members/:id/effective-permissions', ({ params }: FakeCall) =>
        params.id === id
          ? { ...access([]), membership_id: id, assignments: [assignment] }
          : access(['core.member.read', 'core.role.read']),
      )
    const { text } = await open(MemberPage, {
      server,
      at: `/members/${id}`,
      routes: [{ path: '/members/:id', component: { render: () => null } }],
    })
    await flushPromises()
    expect(text()).toContain('تا پایان ۱۴۰۵/۰۷/۱۰')
    expect(text()).not.toContain('۰۰:۰۰')
  })
})

describe('ExportPage', () => {
  const ID = '0190a000-0000-7000-8000-0000000000f7'
  type Export = components['schemas']['ExportOut']
  const row = (changes: Partial<Record<keyof Export, unknown>> = {}) => ({
    id: ID,
    status: 'completed',
    created_at: '2026-12-24T21:00:00Z', // ۴ دی ۱۴۰۵ ساعت ۰۰:۳۰ به وقت تهران
    expires_at: null,
    size_bytes: 2048,
    error: null,
    ...changes,
  })
  const readOnly = () => aMe({ tenant: { ...TENANT, status: 'read_only' } })

  it('works in a read-only business too, and the file has the Jalali day of Tehran in its name', async () => {
    let name = ''
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      name = this.download
    })
    URL.createObjectURL = vi.fn(() => 'blob:x')
    const server = new FakeServer()
      .on('GET /me', readOnly())
      .on('GET /core/jobs', aPage([]))
      .on('POST /core/exports', row())
      .on('GET /core/exports/:id', row())
      .on('GET /core/exports/:id/download', new Response('x', { headers: { 'Content-Type': 'application/zip' } }))
    const { press } = await open(ExportPage, {
      server,
      permissions: ['core.export.create', 'core.export.download', 'core.job.read'],
    })
    await press('ساختن خروجی')
    expect(server.called('POST /core/exports')).toHaveLength(1)
    await flushPromises()
    await press('گرفتن پرونده')
    await vi.waitFor(() => expect(name).toBe('hesabketab-1405-10-04.hkx'))
  })
  it('somebody who may only ask for it hears that it was asked for, and does not ask twice', async () => {
    const server = new FakeServer().on('POST /core/exports', row({ status: 'queued' }))
    const { press, button, text } = await open(ExportPage, { server, permissions: ['core.export.create'] })
    await press('ساختن خروجی')
    expect(text()).toContain('درخواست شما ثبت شد')
    expect(button('ساختن خروجی').attributes('disabled')).toBeDefined()
    expect(server.calls.some(({ path }) => path === `/core/exports/${ID}`)).toBe(false)
  })
})

describe('SessionsPage', () => {
  it('asks before it signs out everywhere', async () => {
    const server = new FakeServer()
      .on('GET /me/sessions', aPage([]))
      .on('GET /me/security-events', aPage([]))
      .on('POST /auth/logout-all', null)
      .on('POST /auth/logout', null)
    const { press, view } = await open(SessionsPage, { server, routes: named })
    const all = 'خروج از همهٔ دستگاه‌ها'
    const outs = () => server.calls.filter(({ path }) => path.startsWith('/auth/logout')).length
    await press(all)
    expect(outs()).toBe(0)
    expect(view.get('[role="dialog"]').text()).toContain('همین یکی هم')
    const last = view.findAll('[role="dialog"] button').at(-1)
    expect(last?.text()).toBe(all)
    await last?.trigger('click')
    await flushPromises()
    expect(outs()).toBe(1)
    expect(assign).toHaveBeenCalledWith('/login')
  })
})

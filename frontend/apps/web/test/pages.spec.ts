import { useCompany } from '@hk/auth'
import type { Amount } from '@hk/money'
import type { IsoDate } from '@hk/jalali'
import { access, aMe, aPage, COMPANY, FakeServer, problem, TENANT, type FakeCall } from '@hk/test-utils'
import { clearToasts, toasts } from '@hk/ui'
import { flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, ref, type Component } from 'vue'
import ActionButton from '../src/components/ActionButton.vue'
import JalaliDateField from '../src/components/JalaliDateField.vue'
import MoneyInput from '../src/components/MoneyInput.vue'
import ProblemNotice from '../src/components/ProblemNotice.vue'
import ShellLayout from '../src/layouts/ShellLayout.vue'
import ChartPage from '../src/modules/accounting/ChartPage.vue'
import FiscalYearPage from '../src/modules/accounting/FiscalYearPage.vue'
import CompaniesPage from '../src/modules/settings/CompaniesPage.vue'
import AssignRoleDialog from '../src/modules/settings/AssignRoleDialog.vue'
import ExportPage from '../src/modules/settings/ExportPage.vue'
import HomePage from '../src/modules/home/HomePage.vue'
import InviteDialog from '../src/modules/settings/InviteDialog.vue'
import PermissionPicker from '../src/modules/settings/PermissionPicker.vue'
import PolicyDialog from '../src/modules/settings/PolicyDialog.vue'
import { routes } from '../src/router/index.ts'
import { usePrefsStore } from '../src/stores/prefs.ts'
import { HkProblem } from '@hk/api-client'
import { open } from './support/app.ts'

const YEAR = '0190a000-0000-7000-8000-0000000000f1'
const OTHER = '0190a000-0000-7000-8000-0000000000c2'
const mine = [
  { id: COMPANY, code: 'main', name: 'فروشگاه', is_active: true },
  { id: OTHER, code: '2', name: 'کارگاه', is_active: true },
]
const companies = (server = new FakeServer()) =>
  server.on('GET /me/companies', aPage(mine)).on('GET /me/branches', aPage([]))
/** مثل پوستهٔ برنامه، که صفحه را بعد از معلوم شدن شرکت نشان می‌دهد */
const inCompany = (page: Component) =>
  defineComponent({
    setup() {
      const company = useCompany()
      void company.ready()
      return () => (company.current ? h(page) : null)
    },
  })

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
})
afterEach(() => {
  document.body.innerHTML = ''
  clearToasts()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('MoneyInput and JalaliDateField', () => {
  async function form(unit: 'IRR' | 'IRT') {
    const amount = ref<Amount | null>(null)
    const date = ref<IsoDate | null>(null)
    const Form = defineComponent({
      setup() {
        usePrefsStore().displayUnit = unit
        return () => [
          h(MoneyInput, {
            label: 'مبلغ',
            modelValue: amount.value,
            'onUpdate:modelValue': (v: Amount | null) => (amount.value = v),
          }),
          h(JalaliDateField, {
            label: 'تاریخ',
            modelValue: date.value,
            'onUpdate:modelValue': (v: IsoDate | null) => (date.value = v),
          }),
        ]
      },
    })
    const page = await open(Form)
    const type = async (label: string, value: string) => {
      await page.field(label).setValue(value)
      await page.field(label).trigger('blur')
      await flushPromises()
    }
    return { ...page, amount, date, type }
  }
  it.each(['۱٬۲۳۴٬۵۰۰', '١٬٢٣٤٬٥٠٠', '1,234,500', '۱۲۳۴۵۰۰', ' 1234500 '])(
    'INV-FE-02: %j is the DTO string of rials',
    async (typed) => {
      const { amount, type, text } = await form('IRR')
      await type('مبلغ', typed)
      expect(amount.value).toBe('1234500')
      expect(text()).toContain('ریال')
    },
  )
  it('INV-FE-02: toman is only a way to write it; the value stays rials and nothing is rounded', async () => {
    const { amount, type, text, field } = await form('IRT')
    await type('مبلغ', '۱٬۲۳۴٬۵۰۰')
    expect(amount.value).toBe('12345000')
    expect(field('مبلغ').element.value).toBe('۱٬۲۳۴٬۵۰۰')
    expect(text()).toContain('تومان')
    await type('مبلغ', 'یک میلیون')
    expect(amount.value).toBeNull()
    expect(field('مبلغ').attributes('aria-invalid')).toBe('true')
  })
  it('a date is Jalali on the page and ISO in the request, and 30 Esfand exists only in a leap year', async () => {
    const { date, type, field } = await form('IRR')
    await type('تاریخ', '۱۴۰۳/۱۲/۳۰')
    expect(date.value).toBe('2025-03-20')
    await type('تاریخ', '1404-1-1')
    expect(date.value).toBe('2025-03-21')
    expect(field('تاریخ').element.value).toBe('۱۴۰۴/۰۱/۰۱')
    await type('تاریخ', '1404/12/30')
    expect(field('تاریخ').attributes('aria-invalid')).toBe('true')
  })
})

describe('what a user may do', () => {
  const permissions = { 'core.role.manage': [{ company_ids: [COMPANY], branch_ids: [] }] } as never
  it('INV-AUTHZ-04: a button without the permission is not there, also when it is only for another company', async () => {
    const see = async (props: Record<string, unknown>) => {
      const page = await open(ActionButton, { props, permissions })
      const count = page.view.findAll('button').length
      page.view.unmount()
      return count
    }
    expect(await see({ permission: 'core.role.manage' })).toBe(1)
    expect(await see({ permission: 'core.role.manage', scope: { company: COMPANY } })).toBe(1)
    expect(await see({ permission: 'core.role.manage', scope: { company: OTHER } })).toBe(0)
    expect(await see({ permission: 'core.member.manage' })).toBe(0)
  })
  it('a read-only business turns every action off and says why', async () => {
    const server = new FakeServer().on('GET /me', aMe({ tenant: { ...TENANT, status: 'read_only' } }))
    const { view } = await open(ActionButton, { server })
    expect(view.get('button').attributes('disabled')).toBeDefined()
    expect(view.get('button').attributes('title')).toBe('فقط می‌توانید ببینید.')
  })
})

describe('ProblemNotice', () => {
  const show = async (status: number, code: string, extra = {}) =>
    open(ProblemNotice, { props: { problem: await HkProblem.from(problem(status, code, extra)), pointers: ['/name'] } })
  it('412 says somebody else changed it and offers the new version', async () => {
    const { view, press, text } = await show(412, 'core.precondition.failed')
    expect(text()).toContain('کس دیگری')
    await press('خواندن نسخهٔ تازه')
    expect(view.emitted('retry')).toHaveLength(1)
  })
  it('missing setup is a list of things to do, not an error', async () => {
    const tasks = [
      { code: 'a', title_key: 'onboarding.unknown_step', link: '/settings/accounting/chart' },
      { code: 'b', title_key: 'x', link: 'https://elsewhere.test' },
    ]
    const { view } = await show(409, 'core.setup.required', { params: { setup_tasks: tasks } })
    expect(view.find('[role="status"]').exists()).toBe(true)
    expect(view.find('[role="alert"]').exists()).toBe(false)
    expect(view.findAll('a').map((link) => link.attributes('href'))).toEqual(['/settings/accounting/chart'])
  })
  it('shows a field error only when the form has no place for it, and a reference for a server fault', async () => {
    const errors = [
      { pointer: '/name', code: 'x', detail: 'نام کوتاه است' },
      { pointer: '/other', code: 'x', detail: 'چیز دیگر' },
    ]
    const field = await show(422, 'core.validation.failed', { errors })
    expect(field.text()).toContain('چیز دیگر')
    expect(field.text()).not.toContain('نام کوتاه است')
    field.view.unmount()
    const fault = await open(ProblemNotice, {
      props: {
        problem: await HkProblem.from(problem(500, 'core.internal.unexpected', {}, { 'X-Request-Id': 'req-1' })),
      },
    })
    expect(fault.text()).toContain('req-1')
  })
})

const policy = (changes = {}) => ({
  id: 'pol',
  name: 'باز کردن قفل',
  company_id: null,
  is_active: true,
  priority: 100,
  created_at: '2026-01-01T00:00:00Z',
  distinct_approvers: true,
  enforce_sod: true,
  subject_type: 'ledger.fiscal_period',
  min_amount: null,
  expires_after_hours: null,
  row_version: 1,
  steps: [{ approver_kind: 'role', role_id: 'manager', min_approvals: 1 }],
  ...changes,
})

describe('FiscalYearPage: locking and unlocking', () => {
  const period = (changes = {}) => ({
    id: 'p1',
    name: 'فروردین',
    status: 'closed',
    start_date: '2026-03-21',
    end_date: '2026-04-20',
    module_locks: [],
    status_changed_at: '2026-05-01T08:00:00Z',
    row_version: 1,
    ...changes,
  })
  const year = (periods: object[], company = COMPANY as string) => ({
    id: YEAR,
    company_id: company,
    name: 'سال مالی ۱۴۰۵',
    status: 'open',
    start_date: '2026-03-21',
    end_date: '2027-03-20',
    finalized_through: null,
    periods,
  })
  const everything = [
    'ledger.fiscal.read',
    'ledger.period.close',
    'ledger.period.reopen',
    'ledger.period.lock',
    'ledger.period.unlock',
    'core.approval.policy.manage',
    'core.approval.request.read',
  ]
  async function page(server: FakeServer, permissions = everything) {
    companies(server)
    const opened = await open(inCompany(FiscalYearPage), {
      server,
      permissions,
      at: `/years/${YEAR}`,
      routes: [{ path: '/years/:id', component: { render: () => null } }],
    })
    await flushPromises()
    await flushPromises()
    return opened
  }

  it('says before the lock that nobody can approve opening it again, and links to the rule', async () => {
    const server = new FakeServer()
      .on('GET /ledger/fiscal-years/:id', year([period()]))
      .on('GET /core/approval-policies', aPage([policy({ company_id: OTHER })])) // قاعدهٔ شرکت دیگر به کار نمی‌آید
      .on('POST /ledger/fiscal-periods/:id/status', { id: 'p1' })
    const { view, press, send, text } = await page(server)
    expect(text()).toContain('هنوز نگفته‌اید چه کسی تأیید کند')
    expect(view.findAll('a').map((a) => a.attributes('href'))).toContain('/settings/approvals?new=ledger.fiscal_period')
    await press('قفل کردن')
    expect(view.get('[role="dialog"]').text()).toContain('هنوز نگفته‌اید چه کسی تأیید کند')
    await send()
    expect(server.called('POST /ledger/fiscal-periods/p1/status')[0]?.body).toEqual({
      to: 'locked',
      override_blockers: false,
    })
    expect(toasts.map(({ message }) => message)).toEqual(['ذخیره شد.'])
  })

  it('INV-APR-03: a rule that nobody can approve is said before the lock, not after it', async () => {
    const DECIDE = 'core.approval.request.decide'
    const people = { me: aMe().id, other: 'u-other' }
    let othersPermissions: string[] = []
    const server = new FakeServer()
      .on('GET /ledger/fiscal-years/:id', year([period()]))
      .on('GET /core/approval-policies', aPage([policy()]))
      .on(
        'GET /core/members',
        aPage(Object.entries(people).map(([id, user_id]) => ({ id, user_id, kind: 'human', status: 'active' }))),
      )
      .on('GET /core/members/:id/effective-permissions', ({ params }: FakeCall) => ({
        ...access(
          params.id === 'other' ? othersPermissions : [...everything, 'core.member.read', 'core.role.read', DECIDE],
        ),
        assignments: [{ role_id: 'manager', in_force: true, scopes: null }],
      }))
    const stuck = await page(server)
    expect(stuck.text()).toContain('کسی جز خودتان نیست که تأیید کند')
    await stuck.press('قفل کردن')
    expect(stuck.view.get('[role="dialog"]').text()).toContain('کسی جز خودتان نیست')
    stuck.view.unmount()
    othersPermissions = [DECIDE]
    const ready = await page(server)
    expect(ready.text()).toContain('قاعدهٔ تأیید آماده است')
  })

  it('a lock that the server refuses for another reason says that reason', async () => {
    const server = new FakeServer()
      .on('GET /ledger/fiscal-years/:id', year([period()]))
      .on('GET /core/approval-policies', aPage([policy()]))
      .on(
        'POST /ledger/fiscal-periods/:id/status',
        problem(409, 'ledger.period.previous_open', { detail: 'ماه قبل باز است' }),
      )
    const { view, press, send } = await page(server)
    await press('قفل کردن')
    await send()
    expect(view.get('[role="dialog"] [role="alert"]').text()).toContain('ماه قبل باز است')
  })

  it('unfinished work is listed; going on needs a reason and is sent as an override', async () => {
    const blockers = [{ module: 'pos', code: 'open_shift', count: 2, ref: null, link: null }]
    const answers = [problem(409, 'ledger.period.close_blocked', { params: { blockers } }), { id: 'p1' }]
    const server = new FakeServer()
      .on('GET /ledger/fiscal-years/:id', year([period({ status: 'open' })]))
      .on('GET /core/approval-policies', aPage([policy()]))
      .on('POST /ledger/fiscal-periods/:id/status', () => answers.shift() ?? null)
    const { view, press, send, field, text } = await page(server)
    expect(text()).toContain('قاعدهٔ تأیید ساخته شده است') // عضوها را نمی‌بیند، پس بیش از این نمی‌داند
    await press('بستن')
    await send()
    expect(view.get('[role="dialog"]').text()).toContain('صندوق فروشگاه: ۲ مورد')
    await send() // بی دلیل فرستاده نمی‌شود
    expect(server.called('POST /ledger/fiscal-periods/p1/status')).toHaveLength(1)
    await field('دلیل').setValue('شیفت آزمایشی بود')
    await send()
    expect(server.called('POST /ledger/fiscal-periods/p1/status')[1]?.body).toEqual({
      to: 'closed',
      reason: 'شیفت آزمایشی بود',
      override_blockers: true,
    })
  })

  it('INV-LED-20: opening a lock asks another person first; only an approval of this lock opens it', async () => {
    const locked = period({ status: 'locked' })
    const request = (status: string, created: string) => ({
      id: `r-${status}`,
      status,
      subject_id: 'p1',
      subject_ref: 'اصلاح فروردین',
      created_at: created,
    })
    let requests: object[] = [request('approved', '2026-04-01T00:00:00Z')] // تأیید قفل پیشین
    const server = new FakeServer()
      .on('GET /ledger/fiscal-years/:id', year([locked]))
      .on('GET /core/approval-policies', aPage([policy()]))
      .on('GET /core/approval-requests', () => aPage(requests))
      .on('POST /ledger/fiscal-periods/:id/unlock-requests', () => {
        requests = [request('pending', '2026-05-02T00:00:00Z'), ...requests]
        return { id: 'r' }
      })
      .on('POST /ledger/fiscal-periods/:id/status', { id: 'p1' })
    const { view, press, send, field, button, queries } = await page(server)
    await press('باز کردن قفل')
    await field('دلیل').setValue('سند اشتباه')
    await send()
    expect(server.called('POST /ledger/fiscal-periods/p1/unlock-requests')[0]?.body).toEqual({ reason: 'سند اشتباه' })
    await flushPromises()
    expect(button('باز کردن قفل').attributes('disabled')).toBeDefined()
    requests = [request('approved', '2026-05-02T00:00:00Z')]
    await queries.invalidateQueries({ queryKey: ['core.approval-requests'] })
    await flushPromises()
    await press('باز کردن قفل')
    expect(view.get('[role="dialog"]').text()).toContain('اصلاح فروردین')
    expect(view.find('[role="dialog"] textarea').exists()).toBe(false) // دلیل را تأییدکننده خوانده است
    await send()
    expect(server.called('POST /ledger/fiscal-periods/p1/status')[0]?.body).toEqual({
      to: 'closed',
      override_blockers: false,
      approval_request_id: 'r-approved',
    })
  })

  it('the year of another company is not shown under this one', async () => {
    const server = new FakeServer()
      .on('GET /ledger/fiscal-years/:id', year([period()], OTHER))
      .on('GET /core/approval-policies', aPage([]))
    const { view, text } = await page(server)
    expect(view.find('table').exists()).toBe(false)
    expect(text()).toContain('شرکت دیگر')
  })

  it('without the permissions there is no step to take', async () => {
    const server = new FakeServer().on('GET /ledger/fiscal-years/:id', year([period()]))
    const { view, text } = await page(server, ['ledger.fiscal.read'])
    const names = view.findAll('tbody button').map((one) => one.text())
    expect(names).toEqual(['تاریخچه'])
    expect(text()).not.toContain('پیش از قفل کردن')
  })
})

describe('CompaniesPage', () => {
  const row = (changes = {}) => ({
    ...mine[0],
    entity_type: 'legal',
    legal_name: null,
    national_id: null,
    economic_code: null,
    is_active: true,
    row_version: 3,
    ...changes,
  })
  it('a new company asks for its first fiscal year, proposes this Jalali year and says it is final', async () => {
    vi.useFakeTimers({ toFake: ['Date'], now: new Date('2025-03-20T20:00:00Z') }) // هنوز ۳۰ اسفند ۱۴۰۳ به وقت تهران نگذشته: ۲۳:۳۰
    const server = companies()
      .on('GET /core/companies', aPage([row()]))
      .on('GET /core/branches', aPage([]))
      .on('POST /core/companies', ({ body }: FakeCall) => ({ ...row(), ...(body as object), id: OTHER }))
    const { view, press, send, field, text } = await open(CompaniesPage, {
      server,
      permissions: ['core.company.manage'],
    })
    await press('ساخت شرکت')
    expect(field('روز شروع').element.value).toBe('۱۴۰۳/۰۱/۰۱')
    expect(field('روز پایان').element.value).toBe('۱۴۰۳/۱۲/۳۰')
    expect(view.get('[role="dialog"]').text()).toContain('حذف')
    await send()
    expect(server.called('POST /core/companies')).toHaveLength(0)
    await field('نام شرکت').setValue('کافهٔ دوم')
    await send()
    expect(server.called('POST /core/companies')[0]?.body).toMatchObject({
      name: 'کافهٔ دوم',
      first_fiscal_year: { start_date: '2024-03-20', end_date: '2025-03-20' },
    })
    expect(text()).toBeTruthy()
  })
  it('an edit carries the version it was made from; 412 keeps what was typed', async () => {
    const server = companies()
      .on('GET /core/companies', aPage([row()]))
      .on('GET /core/branches', aPage([]))
      .on('PATCH /core/companies/:id', problem(412, 'core.precondition.failed'))
    const { view, press, send, field } = await open(CompaniesPage, { server, permissions: ['core.company.manage'] })
    await press('ویرایش مشخصات')
    await field('نام شرکت').setValue('نام تازهٔ من')
    await send()
    expect(server.called(`PATCH /core/companies/${COMPANY}`)[0]?.headers.get('If-Match')).toBe('"3"')
    expect(view.get('[role="dialog"]').text()).toContain('کس دیگری')
    expect(field('نام شرکت').element.value).toBe('نام تازهٔ من')
  })
})

describe('an optional field that was written wrong is not the same as an empty one', () => {
  const ROLE = {
    id: '1',
    code: 'seller',
    name: 'seller',
    is_system: true,
    is_active: true,
    grants_all: false,
    description: null,
  }
  it('a role with a mistyped last day is not given for ever', async () => {
    const server = new FakeServer()
      .on('GET /core/roles', aPage([ROLE]))
      .on('POST /core/members/:id/role-assignments', { warnings: [] })
    const { view, field, send } = await open(AssignRoleDialog, { server, props: { open: false, memberId: 'm1' } })
    await view.setProps({ open: true })
    await flushPromises()
    await field('نقش').setValue('1')
    const until = field('تا چه روزی؟ (اختیاری)')
    await until.setValue('۱۴۰۵/۱۲/۳۰')
    await until.trigger('blur')
    await send()
    expect(server.called('POST /core/members/m1/role-assignments')).toHaveLength(0)
    await until.setValue('۱۴۰۵/۱۲/۲۹')
    await until.trigger('blur')
    await send()
    expect(server.called('POST /core/members/m1/role-assignments')[0]?.body).toMatchObject({
      valid_to: '2027-03-21T00:00:00+03:30',
    })
  })
  it('INV-FE-02: a rule from an amount up sends rials, and a mistyped amount is not sent as "every amount"', async () => {
    const server = companies()
      .on('GET /core/roles', aPage([ROLE]))
      .on('POST /core/approval-policies', {})
    const { view, field, send } = await open(PolicyDialog, {
      server,
      permissions: ['core.role.read'],
      props: { open: false, policy: null, subject: 'ledger.journal' },
    })
    await view.setProps({ open: true })
    await flushPromises()
    expect(field('نام قاعده').element.value).toBe('ثبت سند حسابداری')
    await field('مرحلهٔ ۱').setValue('role:1')
    const from = field('از چه مبلغی به بالا؟ (اختیاری)')
    await from.setValue('ده هزار')
    await from.trigger('blur')
    await send()
    expect(server.called('POST /core/approval-policies')).toHaveLength(0)
    usePrefsStore().displayUnit = 'IRT'
    await flushPromises()
    await from.setValue('۱٬۰۰۰٬۰۰۰')
    await from.trigger('blur')
    await send()
    expect(server.called('POST /core/approval-policies')[0]?.body).toMatchObject({
      subject_type: 'ledger.journal',
      min_amount: '10000000',
      steps: [{ approver_kind: 'role', role_id: '1', min_approvals: 1 }],
    })
  })
})

describe('PermissionPicker', () => {
  const some = (module: 'core' | 'ledger', action: string, count: number) =>
    Array.from({ length: count }, (_, n) => ({ code: `${module}.${action}${String(n)}.read`, module, risk: 'normal' }))

  it('INV-FE-06: a search opens what it found, but a long answer stays folded so that typing stays quick', async () => {
    const permissions = [...some('core', 'other', 40), ...some('ledger', 'thing', 12)]
    const { view } = await open(PermissionPicker, { props: { permissions, modelValue: {} } })
    const shown = () => document.querySelectorAll('input[type="checkbox"]').length
    expect(shown()).toBe(0)
    await view.get('input[type="search"]').setValue('read')
    expect(document.querySelectorAll('button[aria-expanded="false"]')).toHaveLength(2)
    expect(shown()).toBe(0)
    await view.get('button[aria-expanded]').trigger('click')
    expect(shown()).toBe(40)
    await view.get('input[type="search"]').setValue('thing')
    expect(shown()).toBe(12)
    await view.get('button[aria-expanded="true"]').trigger('click')
    expect(shown()).toBe(0)
  })
})

describe('ChartPage', () => {
  const node = (code: string, parent: string | null, name: string) => {
    const kind = parent === null ? 'group' : 'account'
    return { id: `id-${code}`, code, parent_id: parent && `id-${parent}`, name, level: 1, kind, is_active: true }
  }

  it('INV-FE-06: opens a short answer by itself, folds a long one, and gives the tree back as it was', async () => {
    const customers = Array.from({ length: 60 }, (_, n) => node(`1${String(n + 10)}`, '1', `حساب ${String(n)}`))
    const accounts = [node('1', null, 'دارایی'), ...customers, node('2', null, 'بدهی'), node('201', '2', 'وام بانک')]
    const server = companies().on('GET /ledger/companies/:id/accounts/tree', { accounts })
    const rows = () => document.querySelectorAll('li').length
    const { view, press } = await open(inCompany(ChartPage), { server, permissions: ['ledger.account.read'] })
    await vi.waitFor(() => expect(rows()).toBe(2))
    const type = (words: string) => view.get('input[type="search"]').setValue(words)
    const [assets, debts] = ['زیرحساب‌های دارایی', 'زیرحساب‌های بدهی']
    await press(debts)
    expect(rows()).toBe(3)
    await type('حساب')
    expect(rows()).toBe(1)
    await press(assets)
    expect(rows()).toBe(61)
    await type('وام')
    expect(view.text()).toContain('وام بانک')
    await press(debts)
    expect(view.text()).not.toContain('وام بانک')
    await type('')
    expect(rows()).toBe(3)
  })
})

describe('HomePage', () => {
  it('INV-FE-06: both cards come together, so the first one does not push the second one down', async () => {
    const server = companies().on('GET /core/setup-tasks', { company_id: COMPANY, tasks: [] })
    let answer: (value: object) => void = () => undefined
    server.on('GET /core/onboarding', () => new Promise<object>((resolve) => (answer = resolve)))
    const permissions = ['core.member.read', 'core.setting.read'] as const
    await open(HomePage, { server, permissions })
    await useCompany().ready()
    await flushPromises()
    expect(document.querySelectorAll('section')).toHaveLength(0)
    expect(document.querySelectorAll('[role="status"]')).toHaveLength(1)
    answer({ completed: true, steps: [] })
    await vi.waitFor(() => expect(document.querySelectorAll('section')).toHaveLength(2))
  })
})

describe('ExportPage', () => {
  it('asks again while the file is being built, but not after the answer is a refusal', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
    const id = '0190a000-0000-7000-8000-0000000000e9'
    const building = { id, status: 'running', created_at: '2026-10-01T08:00:00Z', error: null, size_bytes: null }
    const server = new FakeServer().on('GET /core/exports/:id', () => building)
    await open(ExportPage, {
      server,
      at: `/?export=${id}`,
      permissions: ['core.export.create', 'core.export.download'],
    })
    const asked = () => server.calls.filter((call) => call.path.startsWith('/core/exports/')).length
    await flushPromises()
    const before = asked()
    expect(before).toBeGreaterThan(0)
    await vi.advanceTimersByTimeAsync(5100)
    expect(asked()).toBe(before + 1)

    // تأیید دوم کهنه شد و کاربر پنجره‌اش را بست
    server.on('GET /core/exports/:id', () => problem(403, 'core.auth.permission_denied'))
    await vi.advanceTimersByTimeAsync(5100)
    expect(asked()).toBe(before + 2)
    await vi.advanceTimersByTimeAsync(30_000)
    expect(asked()).toBe(before + 2)
  })
})

describe('InviteDialog', () => {
  it('invites with the plain member role chosen, so the new person gets notifications', async () => {
    const role = (id: string, code: string, extra = {}) => ({
      id,
      code,
      name: code,
      is_system: true,
      is_active: true,
      grants_all: false,
      description: null,
      ...extra,
    })
    const server = new FakeServer()
      .on(
        'GET /core/roles',
        aPage([role('1', 'member'), role('2', 'seller'), role('3', 'owner', { grants_all: true })]),
      )
      .on('POST /core/members/invitations', { member: {}, warnings: [] })
    const { view, field, send, text } = await open(InviteDialog, { server, props: { open: false } })
    await view.setProps({ open: true })
    await flushPromises()
    expect(view.findAll('input[type="checkbox"]')).toHaveLength(2) // نقش مالک از این‌جا داده نمی‌شود
    await field('نام').setValue('سارا')
    await field('شمارهٔ موبایل').setValue('۰۹۰۰۱۱۱۲۲۳۳')
    await send()
    expect(server.called('POST /core/members/invitations')[0]?.body).toEqual({
      channel: 'sms',
      display_name: 'سارا',
      phone: '۰۹۰۰۱۱۱۲۲۳۳',
      role_ids: ['1'],
    })
    expect(text()).toContain('سارا')
  })
})

describe('ShellLayout', () => {
  async function shell(server: FakeServer, permissions: readonly string[], at = '/') {
    companies(server).on('GET /meta/client-config', { amount_display_unit: 'IRT' })
    const stubs = routes.map((route) => ({ ...route, component: { render: () => null } })) as never
    const page = await open(ShellLayout, { server, permissions, routes: stubs, at })
    void useCompany().ready()
    await flushPromises()
    await flushPromises()
    return page
  }
  it('the menu has only the pages of the user, and the unit of the business is used', async () => {
    const { view } = await shell(new FakeServer(), ['core.role.read', 'ledger.account.read'])
    expect(view.findAll('nav a').map((link) => link.attributes('href'))).toEqual([
      '/',
      '/settings/accounting/chart',
      '/settings/roles',
    ])
    expect(usePrefsStore().displayUnit).toBe('IRT')
    expect(view.text()).not.toContain('فقط می‌توانید ببینید')
  })
  it('choosing another company leaves a page that belongs to the first one', async () => {
    const { view, router } = await shell(
      new FakeServer(),
      ['ledger.fiscal.read'],
      `/settings/accounting/fiscal-years/${YEAR}`,
    )
    await view.get('[data-testid="company-switcher"]').setValue(OTHER)
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/settings/accounting/fiscal-years')
    expect(view.get('[data-testid="current-company"]').text()).toBe('کارگاه')
    expect(sessionStorage.getItem('hk.company.v1')).toBe(OTHER)
  })
  it('a support session shows a bar that cannot be closed and has no bell', async () => {
    const server = new FakeServer().on('GET /me', aMe({ session: null }))
    const { view } = await shell(server, ['core.notification.self'])
    expect(view.text()).toContain('پشتیبان')
    expect(view.find('a[href="/notifications"]').exists()).toBe(false)
  })
})

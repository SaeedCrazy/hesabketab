import { useAuthGate, useSession } from '@hk/auth'
import { aMe, aPage, COMPANY, FakeServer, problem, SESSION, TENANT } from '@hk/test-utils'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest'
import { defineComponent, h } from 'vue'
import AuthDialogs from '../src/modules/auth/AuthDialogs.vue'
import BusinessesPage from '../src/modules/auth/BusinessesPage.vue'
import HandoffPage from '../src/modules/auth/HandoffPage.vue'
import InvitationPage from '../src/modules/auth/InvitationPage.vue'
import LoginFlow from '../src/modules/auth/LoginFlow.vue'
import SecondFactorPage from '../src/modules/auth/SecondFactorPage.vue'
import { handoffUrl, handoffWaits, takeFragment } from '../src/modules/auth/handoff.ts'
import { createTestApp, open } from './support/app.ts'

const login = (changes = {}) => ({ status: 'ok', mfa_token: null, mfa_methods: null, ...changes })
const signedOut = () => new FakeServer().on('GET /me', problem(401, 'core.auth.unauthenticated'))

let assign: MockInstance<Location['assign']>
beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  history.replaceState(null, '', '/')
  assign = vi.spyOn(location, 'assign').mockImplementation(() => undefined)
})
afterEach(() => {
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('LoginFlow', () => {
  it('signs in with a password; an empty form asks nothing of the server', async () => {
    const server = signedOut().on('POST /auth/login', login())
    const { view, field, send, text } = await open(LoginFlow, { server, signedOut: true })
    await send()
    expect(server.calls).toEqual([])
    expect(text()).toContain('پر کردن این فیلد لازم است')
    await field('شمارهٔ موبایل یا ایمیل').setValue('۰۹۰۰۱۱۱۲۲۳۳')
    await field('رمز عبور').setValue('یک رمز')
    await send()
    expect(server.called('POST /auth/login')[0]?.body).toEqual({ login: '۰۹۰۰۱۱۱۲۲۳۳', password: 'یک رمز' })
    expect(view.emitted('done')).toHaveLength(1)
  })

  it('goes on to the second factor with the ticket and offers the other way', async () => {
    const server = signedOut()
      .on('POST /auth/login', login({ status: 'mfa_required', mfa_token: 'ticket', mfa_methods: ['recovery', 'totp'] }))
      .on('POST /auth/mfa/verify', login())
    const { view, field, press, send } = await open(LoginFlow, { server, signedOut: true })
    await field('شمارهٔ موبایل یا ایمیل').setValue('a')
    await field('رمز عبور').setValue('b')
    await send()
    await field('کد برنامهٔ رمزساز').setValue('۱۲۳ ۴۵۶')
    await press('کد بازیابی')
    expect(field('کد بازیابی').element.value).toBe('') // کد رمزساز به راه دیگر نمی‌رود
    await field('کد بازیابی').setValue('ABCD-1234')
    await send()
    expect(server.called('POST /auth/mfa/verify')[0]?.body).toEqual({
      method: 'recovery',
      code: 'ABCD-1234',
      mfa_token: 'ticket',
    })
    expect(view.emitted('done')).toHaveLength(1)
  })

  it('takes a one-time code in Persian digits', async () => {
    const server = signedOut().on('POST /auth/otp/request', { challenge: 'c1' }).on('POST /auth/otp/verify', login())
    const { view, field, press, send } = await open(LoginFlow, { server, signedOut: true })
    await view.findAll('[role="radio"]')[1]?.trigger('click')
    await field('شمارهٔ موبایل').setValue('09001112233')
    await send()
    expect(server.called('POST /auth/otp/request')[0]?.body).toEqual({ purpose: 'login', phone: '09001112233' })
    await field('کد پیامک‌شده').setValue('۱۲ ۳۴۵۶')
    await send()
    expect(server.called('POST /auth/otp/verify')[0]?.body).toEqual({ challenge: 'c1', code: '123456' })
    expect(view.emitted('done')).toHaveLength(1)
    await expect(press('ارسال دوباره')).rejects.toThrow() // تا یک دقیقه دکمه شمارش معکوس است
  })

  it('a password that must change is replaced and the person signs in again', async () => {
    const server = signedOut()
      .on('POST /auth/login', login({ status: 'password_change_required', mfa_token: 'ticket' }))
      .on('POST /auth/password/reset', null)
    const { view, field, send, text } = await open(LoginFlow, { server, signedOut: true })
    await field('شمارهٔ موبایل یا ایمیل').setValue('a')
    await field('رمز عبور').setValue('b')
    await send()
    await field('رمز تازه').setValue('چهار واژه بی ربط')
    await field('تکرار رمز تازه').setValue('چهار واژه بی')
    await send()
    expect(server.called('POST /auth/password/reset')).toHaveLength(0)
    await field('تکرار رمز تازه').setValue('چهار واژه بی ربط')
    await send()
    expect(server.called('POST /auth/password/reset')[0]?.body).toEqual({
      mfa_token: 'ticket',
      new_password: 'چهار واژه بی ربط',
    })
    expect(text()).toContain('رمز تازه ذخیره شد')
    expect(view.emitted('done')).toBeUndefined()
  })
})

describe('InvitationPage', () => {
  const at = `/invitation/${COMPANY}`
  const routes = [{ path: '/invitation/:id', component: InvitationPage }]
  it('keeps the token in the fragment, proves the phone and asks a new person for a name', async () => {
    history.replaceState(null, '', `${at}#secret-token`)
    let known = false
    const server = new FakeServer()
      .on('GET /me', () => (known ? aMe({ tenant: null }) : problem(401, 'core.auth.unauthenticated')))
      .on('GET /me/tenants', aPage([]))
      .on('POST /auth/otp/request', { challenge: 'c1' })
      .on('POST /auth/otp/verify', () => {
        known = true
        return login()
      })
      .on('POST /core/members/invitations/:id/accept', { id: 'm' })
    const { view, field, press, send, router } = await open(InvitationPage, { server, routes, at, signedOut: true })
    await press('فرستادن کد')
    expect(server.called('POST /auth/otp/request')[0]?.body).toEqual({ purpose: 'invitation', token: 'secret-token' })
    await field('کد پیامک‌شده').setValue('123456')
    await send()
    const name = field('نام شما')
    expect(name.element.value).toBe('کاربر نمونه') // نامی که دعوت‌کننده نوشته است
    await name.setValue('  ')
    await send()
    expect(server.called(`POST /core/members/invitations/${COMPANY}/accept`)).toHaveLength(0)
    await name.setValue('سارا نمونه')
    await send()
    const [accepted] = server.called(`POST /core/members/invitations/${COMPANY}/accept`)
    expect(accepted?.body).toEqual({ token: 'secret-token', display_name: 'سارا نمونه' })
    expect(router.currentRoute.value.path).toBe('/')
    expect(server.calls.filter(({ path, query }) => `${path}?${String(query)}`.includes('secret-token'))).toEqual([])
    for (const storage of [localStorage, sessionStorage]) {
      const kept = Array.from({ length: storage.length }, (_, i) => storage.getItem(storage.key(i) ?? ''))
      expect(kept.join()).not.toContain('secret-token')
    }
    view.unmount()
  })
  it('a member of another business joins with the name of the account', async () => {
    history.replaceState(null, '', `${at}#t`)
    const server = new FakeServer()
      .on('GET /me/tenants', aPage([{ id: 'x' }]))
      .on('POST /core/members/invitations/:id/accept', problem(410, 'core.invitation.expired'))
    const { send, text } = await open(InvitationPage, { server, routes, at })
    expect(text()).toContain('کاربر نمونه')
    await send()
    expect(server.called(`POST /core/members/invitations/${COMPANY}/accept`)[0]?.body).toEqual({ token: 't' })
    expect(text()).toContain('دعوت')
  })
  /** دعوتی برای کسی که همین شماره‌اش در کسب‌وکار دیگری عضو است؛ `known` یعنی نشستش باز شده */
  async function toKnownPhone(verified: object) {
    history.replaceState(null, '', `${at}#t`)
    const state = { known: false }
    const server = new FakeServer()
      .on('GET /me', () => (state.known ? aMe({ tenant: null }) : problem(401, 'core.auth.unauthenticated')))
      .on('GET /me/tenants', aPage([{ id: 'x' }]))
      .on('POST /auth/otp/request', { challenge: 'c1' })
      .on('POST /auth/otp/verify', verified)
    const page = await open(InvitationPage, { server, routes, at, signedOut: true })
    await page.press('فرستادن کد')
    await page.field('کد پیامک‌شده').setValue('123456')
    return { ...page, state }
  }
  it('INV-IAM-15: an account with a second factor proves it here and then joins', async () => {
    const page = await toKnownPhone(login({ status: 'mfa_required', mfa_token: 'ticket', mfa_methods: ['totp'] }))
    page.server
      .on('POST /auth/mfa/verify', () => {
        page.state.known = true
        return login()
      })
      .on('POST /core/members/invitations/:id/accept', { id: 'm' })
    await page.send()
    await page.field('کد برنامهٔ رمزساز').setValue('654321')
    await page.send()
    expect(page.server.called('POST /auth/mfa/verify')[0]?.body).toEqual({
      method: 'totp',
      code: '654321',
      mfa_token: 'ticket',
    })
    expect(page.text()).toContain('کاربر نمونه')
    await page.send()
    expect(page.server.called(`POST /core/members/invitations/${COMPANY}/accept`)[0]?.body).toEqual({ token: 't' })
    expect(page.router.currentRoute.value.path).toBe('/')
  })
  it('a password that must change is changed here; the invitation is not lost', async () => {
    const page = await toKnownPhone(login({ status: 'password_change_required', mfa_token: 'ticket' }))
    page.server.on('POST /auth/password/reset', null)
    await page.send()
    await page.field('رمز تازه').setValue('چهار واژه بی ربط')
    await page.field('تکرار رمز تازه').setValue('چهار واژه بی ربط')
    await page.send()
    expect(page.text()).toContain('رمز تازه ذخیره شد')
    expect(page.button('فرستادن کد').exists()).toBe(true)
    expect(location.hash).toBe('#t')
  })
  it('"this account is not mine" signs out, stays at the invitation and keeps its token out of every request', async () => {
    history.replaceState(null, '', `${at}#t`)
    const reload = vi.spyOn(location, 'reload').mockImplementation(() => undefined)
    const server = new FakeServer().on('GET /me/tenants', aPage([{ id: 'x' }])).on('POST /auth/logout', null)
    const { press } = await open(InvitationPage, { server, routes, at })
    await press('این حساب من نیست؛ خروج و ادامه')
    expect(server.called('POST /auth/logout')).toHaveLength(1)
    expect(reload).toHaveBeenCalledOnce()
    expect(assign).not.toHaveBeenCalled()
    expect(location.hash).toBe('#t')
  })
  it('a link that lost its end says so', async () => {
    history.replaceState(null, '', at)
    const { text, view } = await open(InvitationPage, { routes, at })
    expect(text()).toContain('پیوند دعوت کامل نیست')
    expect(view.find('button').exists()).toBe(false)
  })
})

describe('handoff between businesses (INV-SEC-05)', () => {
  it('takes the token out of the address at once and keeps the port of the host', () => {
    history.replaceState(null, '', '/handoff#one-time')
    expect(takeFragment()).toBe('one-time')
    expect(location.href).not.toContain('one-time')
    expect(takeFragment()).toBe('')
    expect(new URL(handoffUrl('second.localhost', 'a b')).hash).toBe('#a%20b')
    expect(() => handoffUrl('evil.test/x', 't')).toThrow()
    expect(() => handoffUrl('user@evil.test', 't')).toThrow()
  })
  it('claims the token, shows whose account it is and opens nothing before the click', async () => {
    history.replaceState(null, '', '/handoff#one-time')
    const server = new FakeServer().on('POST /auth/session-handoff', login())
    const { router, press, text } = await open(HandoffPage, { server, at: '/handoff' })
    expect(server.called('POST /auth/session-handoff')[0]?.body).toEqual({ handoff_token: 'one-time' })
    expect(text()).toContain('کاربر نمونه')
    expect(text()).toContain('فروشگاه نمونه')
    expect(handoffWaits()).toBe(true)
    expect(router.currentRoute.value.path).toBe('/handoff')
    await press('بله، ادامه می‌دهم')
    expect(handoffWaits()).toBe(false)
    expect(router.currentRoute.value.path).toBe('/')
  })
  it('a refused token leaves no waiting mark, and "not me" signs out', async () => {
    history.replaceState(null, '', '/handoff#used')
    const server = new FakeServer().on('POST /auth/session-handoff', problem(401, 'core.auth.handoff_invalid'))
    const refused = await open(HandoffPage, { server, at: '/handoff' })
    expect(handoffWaits()).toBe(false)
    refused.view.unmount()

    history.replaceState(null, '', '/handoff#fresh')
    const other = new FakeServer().on('POST /auth/session-handoff', login()).on('POST /auth/logout', null)
    const page = await open(HandoffPage, { server: other, at: '/handoff' })
    await page.press('این حساب من نیست')
    expect(other.called('POST /auth/logout')).toHaveLength(1)
    expect(assign).toHaveBeenCalledWith('/login')
    expect(handoffWaits()).toBe(false)
  })
  it('a sign-out that did not work keeps the mark: it is still the account of somebody else', async () => {
    history.replaceState(null, '', '/handoff#fresh')
    const server = new FakeServer()
      .on('POST /auth/session-handoff', login())
      .on('POST /auth/logout', problem(503, 'core.internal.unavailable'))
    const { press } = await open(HandoffPage, { server, at: '/handoff' })
    await press('این حساب من نیست')
    expect(handoffWaits()).toBe(true)
    expect(assign).not.toHaveBeenCalled()
  })
  it('opens another business at its own host with the token behind #', async () => {
    const rows = [
      { ...TENANT, host: 'sample.localhost', role: 'x' },
      { ...TENANT, id: 't2', display_name: 'کافهٔ دوم', status: 'read_only', host: 'second.localhost' },
    ]
    const server = new FakeServer()
      .on('GET /me/tenants', aPage(rows))
      .on('POST /auth/switch-tenant', { status: 'handoff', host: 'second.localhost', handoff_token: 'tok' })
    const { press, text } = await open(BusinessesPage, { server })
    expect(text()).toContain('فقط دیدن')
    await press('باز کردن کافهٔ دوم')
    expect(server.called('POST /auth/switch-tenant')[0]?.body).toEqual({ tenant_id: 't2' })
    const target = new URL(String(assign.mock.calls[0]?.[0]))
    expect([target.hostname, target.pathname, target.search, target.hash]).toEqual([
      'second.localhost',
      '/handoff',
      '',
      '#tok',
    ])
  })
})

describe('SecondFactorPage', () => {
  const half = (methods: string[]) => aMe({ session: { ...SESSION, mfa_pending: true, mfa_methods: methods as never } })
  it('asks for a factor and goes back to the page', async () => {
    let done = false
    const server = new FakeServer()
      .on('GET /me', () => (done ? aMe() : half(['totp'])))
      .on('POST /auth/mfa/verify', () => {
        done = true
        return login()
      })
    const { field, send, router } = await open(SecondFactorPage, { server, at: '/second-factor?next=/profile' })
    await field('کد برنامهٔ رمزساز').setValue('123456')
    await send()
    expect(router.currentRoute.value.path).toBe('/profile')
  })
  it('an owner without any factor sets up an authenticator here, with a QR code made in the browser', async () => {
    let done = false
    const uri = 'otpauth://totp/x?secret=JBSWY3DPEHPK3PXP'
    const server = new FakeServer()
      .on('GET /me', () => (done ? aMe() : half([])))
      .on('POST /auth/totp', { secret: 'JBSWY3DPEHPK3PXP', uri })
      .on('POST /auth/totp/confirm', () => {
        done = true
        return { recovery_codes: ['AAAA-1111', 'BBBB-2222'] }
      })
    const { view, field, press, send, text, router } = await open(SecondFactorPage, { server, at: '/second-factor' })
    await field('رمز فعلی').setValue('رمز من')
    await send()
    expect(server.called('POST /auth/totp')[0]?.body).toEqual({ password: 'رمز من' })
    expect(view.get('svg[role="img"] path').attributes('d')?.length).toBeGreaterThan(1000)
    expect(text()).toContain('JBSW Y3DP EHPK 3PXP')
    await field('کد برنامهٔ رمزساز').setValue('123456')
    await send()
    expect(text()).toContain('AAAA-1111')
    expect(router.currentRoute.value.path).toBe('/second-factor') // تا کدها را نگه ندارد جلو نمی‌رود
    await view.get('input[type="checkbox"]').setValue(true)
    await press('ادامه')
    expect(router.currentRoute.value.path).toBe('/')
  })
})

describe('AuthDialogs', () => {
  /** صفحه‌ای با یک فرم که پشت دروازه ذخیره می‌شود */
  async function page(server: FakeServer) {
    const app = await createTestApp({ server })
    const Page = defineComponent({
      setup() {
        const gate = useAuthGate()
        const session = useSession()
        return () => [
          h('input', { id: 'typed' }),
          h('i', gate.challenge.value ?? ''),
          h('b', session.me?.display_name),
          h(AuthDialogs),
        ]
      },
    })
    const view = mount(Page, { attachTo: document.body, global: { plugins: app.plugins, stubs: { teleport: true } } })
    const save = () =>
      app.api.POST('/api/v1/core/roles', {
        params: { header: { 'Idempotency-Key': 'k-1' } },
        body: { code: 'x', name: 'x', permissions: [] },
      })
    return { ...app, view, save }
  }
  const submit = async (view: Awaited<ReturnType<typeof page>>['view']) => {
    await view.get('form').trigger('submit')
    await flushPromises()
    await flushPromises()
  }

  it('an expired session: the form stays, the same person signs in and the same request goes again', async () => {
    let expired = true
    const server = new FakeServer()
      .on('POST /core/roles', () => (expired ? problem(401, 'core.auth.unauthenticated') : { id: 'r1' }))
      .on('POST /auth/login', () => {
        expired = false
        return login()
      })
    const { view, save } = await page(server)
    await view.get('#typed').setValue('نیمه‌کاره')
    const saving = save()
    await vi.waitFor(() => {
      expect(view.find('[role="dialog"]').exists()).toBe(true)
    })
    const inputs = view.findAll('[role="dialog"] input')
    await inputs[0]?.setValue('a')
    await inputs[1]?.setValue('b')
    await submit(view)
    expect((await saving).data).toEqual({ id: 'r1' })
    const keys = server.called('POST /core/roles').map(({ headers }) => headers.get('Idempotency-Key'))
    expect(keys).toEqual(['k-1', 'k-1'])
    expect(view.get<HTMLInputElement>('#typed').element.value).toBe('نیمه‌کاره')
    expect(view.find('[role="dialog"]').exists()).toBe(false)
  })

  it('INV-SEC-05: another person who signs in never sees the page of the first one', async () => {
    let me = aMe()
    const server = new FakeServer()
      .on('GET /me', () => me)
      .on('POST /core/roles', problem(401, 'core.auth.unauthenticated'))
      .on('POST /auth/login', () => {
        me = aMe({ id: 'somebody-else' as never })
        return login()
      })
    const { view, save } = await page(server)
    void save().catch(() => undefined)
    await vi.waitFor(() => {
      expect(view.find('[role="dialog"]').exists()).toBe(true)
    })
    const inputs = view.findAll('[role="dialog"] input')
    await inputs[0]?.setValue('a')
    await inputs[1]?.setValue('b')
    await submit(view)
    expect(assign).toHaveBeenCalledWith('/')
    expect(server.called('POST /core/roles')).toHaveLength(1) // کار آدم نخست با نشست آدم دوم فرستاده نمی‌شود
  })

  it('a critical action asks for a fresh factor and repeats; closing the window gives it up', async () => {
    let fresh = false
    const server = new FakeServer()
      .on('GET /me', aMe({ session: { ...SESSION, mfa_methods: ['totp'] } }))
      .on('POST /core/roles', () => (fresh ? { id: 'r1' } : problem(401, 'core.auth.mfa_step_up_required')))
      .on('POST /auth/mfa/verify', () => {
        fresh = true
        return login()
      })
    const { view, save } = await page(server)
    const saving = save()
    await vi.waitFor(() => {
      expect(view.find('[role="dialog"] form').exists()).toBe(true)
    })
    await view.get('[role="dialog"] input').setValue('123456')
    await submit(view)
    expect((await saving).data).toEqual({ id: 'r1' })
    expect(server.called('POST /auth/mfa/verify')[0]?.body).toEqual({ method: 'totp', code: '123456' })

    fresh = false
    const given = save()
    const outcome = expect(given).rejects.toMatchObject({ code: 'core.auth.mfa_step_up_required' })
    await vi.waitFor(() => {
      expect(view.find('[role="dialog"]').exists()).toBe(true)
    })
    await view.get('[role="dialog"] button[aria-label]').trigger('click')
    await outcome
  })
})

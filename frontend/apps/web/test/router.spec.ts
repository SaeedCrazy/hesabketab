import { aMe, access, aPage, COMPANY, FakeServer, MEMBERSHIP, problem, SESSION } from '@hk/test-utils'
import { createHkI18n } from '@hk/i18n'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp } from 'vue'
import { createMemoryHistory, type Router } from 'vue-router'
import { installWebApp } from '../src/app/web.ts'
import { handoffWaits, holdHandoff } from '../src/modules/auth/handoff.ts'
import { safeNext } from '../src/router/guard.ts'
import { reloadOnce, routes } from '../src/router/index.ts'

const companies = { id: COMPANY, code: 'main', name: 'شرکت نمونه', is_active: true, is_default: true }

function serve(server: FakeServer, permissions: readonly string[] = []): FakeServer {
  return new FakeServer()
    .on('GET /me', aMe())
    .on('GET /core/members/:id/effective-permissions', access(permissions))
    .on('GET /me/companies', aPage([companies]))
    .on('GET /me/branches', aPage([]))
    .fallback(server)
}

/** همان سیم‌کشی برنامه با سرور ساختگی، که مستقیم با یک نشانی باز شده است؛ صفحه‌ها سوار نمی‌شوند */
async function open(server: FakeServer, path: string): Promise<Router> {
  const history = createMemoryHistory()
  history.replace(path)
  const app = createApp({ render: () => null })
  const { router } = installWebApp(app, { i18n: createHkI18n(), fetch: server.fetch, history })
  await router.isReady()
  return router
}
async function visit(server: FakeServer, path: string) {
  return (await open(server, path)).currentRoute.value
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
})
afterEach(() => localStorage.clear())

describe('router guard', () => {
  const nobody = () => new FakeServer().on('GET /me', problem(401, 'core.auth.unauthenticated'))

  it('sends a visitor to login and remembers the page, with its query and fragment', async () => {
    const at = await visit(nobody(), '/settings/accounting/mapping?key=sales.revenue#row')
    expect(at.name).toBe('login')
    expect(at.query['next']).toBe('/settings/accounting/mapping?key=sales.revenue#row')
  })
  it('keeps login away from somebody who is signed in and follows only a path of this app', async () => {
    expect((await visit(serve(new FakeServer()), '/login?next=/profile')).fullPath).toBe('/profile')
    expect((await visit(serve(new FakeServer()), '/login?next=https://elsewhere.test/')).fullPath).toBe('/')
    expect((await visit(serve(new FakeServer()), '/login?next=//elsewhere.test/a')).fullPath).toBe('/')
  })
  it('serves 404 and the invitation without asking who it is', async () => {
    const server = nobody()
    expect((await visit(server, '/no/such/page')).name).toBe('not-found')
    expect((await visit(server, `/invitation/${COMPANY}`)).name).toBe('invitation')
    expect(server.calls).toEqual([])
    // شناسهٔ بدشکل صفحه ندارد، پس به API هم نمی‌رسد
    expect((await visit(server, '/invitation/1')).name).toBe('not-found')
  })
  it('finishes a half sign-in first and gives a stranger only the list of businesses', async () => {
    const pending = aMe({ session: { ...SESSION, mfa_pending: true } })
    const half = await visit(serve(new FakeServer()).on('GET /me', pending), '/settings/members')
    expect(half.name).toBe('second-factor')
    expect(half.query['next']).toBe('/settings/members')
    const stranger = await visit(serve(new FakeServer()).on('GET /me', aMe({ tenant: null })), '/')
    expect(stranger.name).toBe('businesses')
  })
  it('INV-AUTHZ-04: a page without its permission becomes the "no access" page at the same address', async () => {
    const at = await visit(serve(new FakeServer(), ['core.role.read']), '/settings/members')
    expect(at.name).toBe('forbidden')
    expect(at.fullPath).toBe('/settings/members')
    expect((await visit(serve(new FakeServer(), ['core.role.read']), '/settings/roles')).name).toBe('roles')
  })
  it('says the server cannot be reached instead of signing the person out', async () => {
    const down = new FakeServer().on('GET /me', () => Promise.reject(new TypeError('network')))
    const at = await visit(down, '/profile')
    expect(at.name).toBe('unreachable')
    expect(at.query['next']).toBe('/profile')
  })
  it('INV-SEC-05: an unconfirmed handoff shows no other page', async () => {
    holdHandoff()
    const server = serve(new FakeServer())
    expect((await visit(server, '/settings/members')).name).toBe('handoff')
    // فقط خود حساب خوانده شده است، نه چیزی از کسب‌وکار
    expect(server.calls.map(({ path }) => path)).toEqual(['/me', `/core/members/${MEMBERSHIP}/effective-permissions`])
    expect(handoffWaits()).toBe(true)
  })
  it('INV-SEC-05: a mark left behind by a session that is over does not lock everybody out of this browser', async () => {
    localStorage.setItem('hk.handoff.unconfirmed', String(Date.now() - 3 * 60_000))
    const server = nobody()
    const at = await visit(server, '/profile')
    expect(at.name).toBe('login')
    expect(at.query['next']).toBe('/profile')
    expect(handoffWaits()).toBe(false)
    // نشانهٔ تازه شاید مال زبانه‌ای باشد که همین حالا نشست را می‌گیرد
    holdHandoff()
    expect((await visit(nobody(), '/profile')).name).toBe('login')
    expect(handoffWaits()).toBe(true)
  })
  it('INV-FE-06: the code of the page is on its way before the session is known', async () => {
    const page = vi.fn(() => Promise.resolve({ default: { render: () => null } }))
    let known: (value: object) => void = () => undefined
    const server = serve(new FakeServer()).on('GET /me', () => new Promise<object>((resolve) => (known = resolve)))
    const history = createMemoryHistory()
    const app = createApp({ render: () => null })
    const { router } = installWebApp(app, { i18n: createHkI18n(), fetch: server.fetch, history })
    router.addRoute({ path: '/new', component: page })
    const visit = router.push('/new')
    await vi.waitFor(() => expect(page).toHaveBeenCalled())
    known(aMe())
    await visit
    expect(router.currentRoute.value.path).toBe('/new')
  })
  it('asks for the session and the access only once', async () => {
    const server = serve(new FakeServer(), ['core.role.read', 'core.member.read'])
    const router = await open(server, '/')
    for (const path of ['/settings/roles', '/settings/members']) await router.push(path)
    expect(server.called('GET /me')).toHaveLength(1)
    expect(server.called(`GET /core/members/${MEMBERSHIP}/effective-permissions`)).toHaveLength(1)
  })
})

describe('a page whose file is gone after a new release', () => {
  const at = (hash = '') => ({ pathname: '/', search: '', hash, reload: vi.fn(), assign: vi.fn() })
  afterEach(() => vi.restoreAllMocks())

  it('INV-SEC-05: is loaded again once, and the token after # is never written into storage', () => {
    const [first, second] = [at(), at()]
    const to = { path: '/invitation/1', fullPath: '/invitation/1#secret-token' }
    expect(reloadOnce(to, first as never)).toBe(true)
    expect(first.assign).toHaveBeenCalledExactlyOnceWith('/invitation/1#secret-token')
    expect(reloadOnce(to, second as never)).toBe(false)
    expect(second.assign).not.toHaveBeenCalled()
    expect(sessionStorage.length + localStorage.length).toBe(1)
    expect(sessionStorage.getItem('hk.reloaded')).toBe('/invitation/1')
  })
  it('is really loaded again when its address with the fragment is already open', () => {
    const page = at('#row')
    expect(reloadOnce({ path: '/', fullPath: '/#row' }, page as never)).toBe(true)
    expect(page.reload).toHaveBeenCalledOnce()
    expect(page.assign).not.toHaveBeenCalled()
  })
  it('says that the server cannot be reached instead of a white page, without the fragment in the address', async () => {
    const online = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
    const router = await open(serve(new FakeServer()), '/')
    const file = vi.fn(() => Promise.resolve({ default: { render: () => null } }))
    file.mockRejectedValue(new TypeError('Failed to fetch dynamically imported module: /assets/a.js'))
    router.addRoute({ path: '/new', component: file })
    await expect(router.push('/new?tab=2#secret-token')).rejects.toThrow('imported module')
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('unreachable'))
    expect(router.currentRoute.value.fullPath).toBe('/unreachable?next=/new?tab=2')
    expect(sessionStorage.length).toBe(0)
    online.mockReturnValue(true)
    file.mockResolvedValue({ default: { render: () => null } })
    await router.push('/new')
    expect(router.currentRoute.value.path).toBe('/new')
  })
})

describe('safeNext', () => {
  it('keeps a path of this app', () => {
    expect(safeNext('/settings/members?q=1#a')).toBe('/settings/members?q=1#a')
  })
  it.each([
    undefined,
    ['/a', '/b'],
    '',
    'settings',
    'https://elsewhere.test',
    'javascript:alert(1)',
    '//elsewhere.test',
    '/\\elsewhere.test',
    '/\t/elsewhere.test',
    '/.//elsewhere.test',
    '/a/..//elsewhere.test',
    '/\n/elsewhere.test',
  ])('refuses %j', (value) => {
    expect(safeNext(value)).toBe('/')
  })
})

describe('routes', () => {
  const i18n = createHkI18n()
  const hasText = (key: string | undefined): boolean => key !== undefined && i18n.global.te(key)

  it('every page has a title and every menu entry a name that exist', () => {
    for (const { path, meta } of routes) {
      expect(hasText(meta?.titleKey), path).toBe(true)
      if (meta?.nav) expect(hasText(meta.nav.labelKey), path).toBe(true)
    }
  })
  it('a page of the business names its permission and the permission has a text', () => {
    const open = ['/', '/profile', '/profile/security', '/profile/sessions']
    for (const { path, name, meta } of routes) {
      if (meta?.audience !== undefined || name === 'forbidden' || open.includes(path)) continue
      expect(hasText(`perm.${meta?.permission ?? ''}`), path).toBe(true)
    }
  })
  it('the menu and the links the server sends are these pages', () => {
    const paths = routes.map(({ path }) => path)
    const menu = routes.filter(({ meta }) => meta?.nav).map(({ path }) => path)
    expect(menu).toEqual([
      '/',
      '/settings/accounting/chart',
      '/settings/accounting/dimensions',
      '/settings/accounting/fiscal-years',
      '/settings/accounting/mapping',
      '/settings/members',
      '/settings/roles',
      '/settings/companies',
      '/settings/general',
      '/settings/approvals',
      '/settings/export',
    ])
    for (const link of ['companies', 'members', 'accounting/chart', 'accounting/fiscal-years', 'accounting/mapping'])
      expect(paths).toContain(`/settings/${link}`)
  })
})

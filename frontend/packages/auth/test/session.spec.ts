import { aMe, access, COMPANY, FakeServer, problem, SESSION, TENANT, type FakeCall } from '@hk/test-utils'
import { createPinia } from 'pinia'
import { createApp, effectScope, ref } from 'vue'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  API_KEY,
  createApi,
  createAuthGate,
  GATE_KEY,
  useApi,
  useAuthGate,
  useCan,
  useCompany,
  useSession,
  watchOtherTabs,
} from '../src/index.ts'

function start(server: FakeServer) {
  const gate = createAuthGate()
  const api = createApi({
    client: { app: 'web', version: '1' },
    gate,
    locale: () => 'fa-IR',
    baseUrl: 'https://a.test',
    fetch: server.fetch,
    retry: { attempts: 1 },
  })
  const pinia = createPinia()
  const host = createApp({}).provide(API_KEY, api).provide(GATE_KEY, gate).use(pinia)
  const run = <T>(work: () => T): T => host.runWithContext(work)
  return { gate, run, session: run(() => useSession(pinia)), company: run(() => useCompany(pinia)) }
}

const signedIn = (permissions: readonly string[] = ['core.role.read']) =>
  new FakeServer().on('GET /me', aMe()).on('GET /core/members/:id/effective-permissions', access(permissions))

beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
})

describe('session', () => {
  it('is ready with the permissions of the member', async () => {
    const { session, run, gate } = start(signedIn())
    expect(session.status).toBe('unknown')
    await Promise.all([session.load(), session.load()])
    expect(session.status).toBe('ready')
    expect(session.isSignedIn).toBe(true)
    expect(session.readOnly).toBe(false)
    expect(gate.armed.value).toBe(true)
    const scope = effectScope()
    scope.run(() => {
      expect(run(() => useCan('core.role.read')).value).toBe(true)
      expect(run(() => useCan('core.role.manage')).value).toBe(false)
      const place = ref<{ company: string }>()
      expect(run(() => useCan('core.role.read', place)).value).toBe(true)
    })
    scope.stop()
  })

  it('asks the server only once for simultaneous readers', async () => {
    const server = signedIn()
    const { session } = start(server)
    await Promise.all([session.load(), session.load(), session.load()])
    expect(server.called('GET /me')).toHaveLength(1)
  })

  it.each([
    ['anonymous', problem(401, 'core.auth.unauthenticated')],
    ['support', problem(403, 'core.auth.forbidden')],
    ['outsider', aMe({ tenant: null })],
    ['second-factor', aMe({ session: { ...SESSION, mfa_pending: true } })],
    ['support', aMe({ session: null })],
  ])('knows a %s browser', async (status, reply) => {
    const { session } = start(signedIn().on('GET /me', reply))
    await session.load()
    expect(session.status).toBe(status)
  })

  it('does not call a broken connection “signed out”', async () => {
    const offline = () => Promise.reject(new TypeError('Failed to fetch'))
    const { session } = start(new FakeServer().on('GET /me', offline))
    await expect(session.load()).rejects.toThrow('Failed to fetch')
    expect(session.status).toBe('unknown')
    const { session: broken } = start(new FakeServer().on('GET /me', problem(503, 'core.db.unavailable')))
    await expect(broken.load()).rejects.toMatchObject({ code: 'core.db.unavailable' })
  })

  it('notices a business that can only be read', async () => {
    const tenant = { ...TENANT, status: 'read_only' }
    const { session } = start(signedIn().on('GET /me', aMe({ tenant })))
    await session.load()
    expect(session.readOnly).toBe(true)
  })

  it('INV-SEC-05 notices another person after signing in again', async () => {
    const server = signedIn()
    const { session } = start(server)
    await session.load()
    expect(await session.resume()).toBe(true)
    server.on('GET /me', aMe({ id: '0190a000-0000-7000-8000-0000000000d2' as never }))
    expect(await session.resume()).toBe(false)
  })

  it('signs out here or everywhere and keeps nothing in the browser storage', async () => {
    const server = signedIn().on('POST /auth/logout', null).on('POST /auth/logout-all', null)
    const { session } = start(server)
    await session.load()
    await session.signOut()
    await session.signOut(true)
    expect(server.calls.map((call) => call.path)).toContain('/auth/logout-all')
    session.update(aMe({ display_name: 'نام تازه' }))
    expect(session.me?.display_name).toBe('نام تازه')
    expect(localStorage.length + sessionStorage.length).toBe(0)
  })

  it('needs the providers', () => {
    const empty = createApp({})
    expect(() => empty.runWithContext(useApi)).toThrow('API client')
    expect(() => empty.runWithContext(useAuthGate)).toThrow('auth gate')
  })
})

describe('company', () => {
  const second = '0190a000-0000-7000-8000-0000000000c2' as typeof COMPANY
  const companies = [
    { id: COMPANY, code: 'main', name: 'یک', base_currency: 'IRR', kind: 'live', is_active: true },
    { id: second, code: 'two', name: 'دو', base_currency: 'IRR', kind: 'live', is_active: true },
  ]
  const branches = [{ id: 'b1', company_id: second, code: 'main', name: 'مرکزی', is_active: true }]
  const server = () =>
    new FakeServer()
      .on('GET /me/companies', { data: companies, page: {} })
      .on('GET /me/branches', { data: branches, page: {} })

  it('starts with the first one and remembers the choice of this tab', async () => {
    const { company } = start(server())
    await company.load()
    expect(company.current?.name).toBe('یک')
    company.select(second)
    expect(company.ownBranches).toHaveLength(1)
    company.select('0190a000-0000-7000-8000-0000000000ff' as never)
    expect(company.id).toBe(second)

    const { company: again } = start(server())
    await again.load()
    expect(again.id).toBe(second)
  })

  it('two tabs keep two companies', async () => {
    const { company } = start(server())
    await company.load()
    company.select(second)
    localStorage.setItem('hk.company.v1', COMPANY) // زبانهٔ دیگر
    const { company: reloaded } = start(server())
    await reloaded.load()
    expect(reloaded.id).toBe(second)
  })

  it('forgets a company that is no longer mine', async () => {
    sessionStorage.setItem('hk.company.v1', 'gone')
    const { company } = start(server())
    await company.load()
    expect(company.id).toBe(COMPANY)
    const { company: none } = start(
      new FakeServer().on('GET /me/companies', { data: [], page: {} }).on('GET /me/branches', { data: [], page: {} }),
    )
    await none.load()
    expect(none.current).toBeNull()
  })

  it('works when the browser forbids storage', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('denied')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('denied')
    })
    const { company } = start(server())
    await company.load()
    company.select(second)
    expect(company.id).toBe(second)
    vi.restoreAllMocks()
  })
})

describe('many companies and branches', () => {
  it('reads every page, and a new device starts with the oldest company', async () => {
    const [oldest, newest] = ['0190a000-0000-7000-8000-000000000001', '0190a000-0000-7000-8000-000000000009']
    const row = (id: string) => ({ id, code: id, name: id, is_active: true })
    const fake = new FakeServer()
      .on('GET /me/companies', ({ query }: FakeCall) =>
        query.get('cursor') === 'two'
          ? { data: [row(oldest)], page: { next_cursor: null } }
          : { data: [row(newest)], page: { next_cursor: 'two' } },
      )
      .on('GET /me/branches', { data: [], page: {} })
    const { company } = start(fake)
    await company.load()
    expect(company.companies.map(({ id }) => id)).toEqual([oldest, newest])
    expect(company.id).toBe(oldest)
  })
})

describe('other tabs', () => {
  it('asks again when the tab is seen after a while or another tab changes the session', async () => {
    const [changed, seen] = [vi.fn(), vi.fn()]
    const stop = watchOtherTabs({ changed, seen }, 0)
    vi.useFakeTimers({ now: Date.now() + 5 })
    document.dispatchEvent(new Event('visibilitychange'))
    expect(seen).toHaveBeenCalledTimes(1)
    vi.useRealTimers()
    const other = new BroadcastChannel('hk.session')
    other.postMessage('changed')
    await vi.waitFor(() => expect(changed).toHaveBeenCalledTimes(1))
    other.close()
    stop()
    document.dispatchEvent(new Event('visibilitychange'))
    expect(seen).toHaveBeenCalledTimes(1)
  })
})

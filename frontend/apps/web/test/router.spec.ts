import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'
import { createAppRouter, routes } from '../src/router/index.ts'
import { useSessionStore } from '../src/stores/session.ts'

describe('router', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('redirects to login with the original path when not signed in', async () => {
    const router = createAppRouter()
    await router.push('/ledger/journal')
    expect(router.currentRoute.value.name).toBe('login')
    expect(router.currentRoute.value.query.next).toBe('/ledger/journal')
  })
  it('lets a signed-in user through and keeps login away from them', async () => {
    const session = useSessionStore()
    expect(await session.signInStub('', 'x')).toBe(false)
    expect(await session.signInStub('admin', 'secret')).toBe(true)
    const router = createAppRouter()
    await router.push('/ledger/journal')
    expect(router.currentRoute.value.name).toBe('ledger-journal')
    await router.push('/login')
    expect(router.currentRoute.value.name).toBe('home')
    session.signOut()
    expect(session.isSignedIn).toBe(false)
  })
  it('serves 404 for unknown paths without sign-in', async () => {
    const router = createAppRouter()
    await router.push('/no/such/page')
    expect(router.currentRoute.value.name).toBe('not-found')
  })
  it('every non-public route has a title key and the menu entries carry nav meta', () => {
    for (const r of routes) expect(r.meta?.titleKey, r.path).toBeTruthy()
    expect(routes.filter((r) => r.meta?.nav).map((r) => r.path)).toEqual(['/', '/ledger/journal'])
  })
})

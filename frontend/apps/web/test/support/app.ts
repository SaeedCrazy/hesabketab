import { API_KEY, GATE_KEY, createApi, createAuthGate, useSession, type AuthGate, type HkApi } from '@hk/auth'
import { createHkI18n, type HkI18n } from '@hk/i18n'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createApp, type Component, type Plugin } from 'vue'
import { createMemoryHistory, createRouter, type RouteRecordRaw, type Router } from 'vue-router'
import { aMe, access, FakeServer } from '@hk/test-utils'

export interface TestAppOptions {
  readonly server?: FakeServer
  readonly routes?: readonly RouteRecordRaw[]
  readonly at?: string
  /** مجوزهای کاربر؛ نبود آن یعنی هیچ */
  readonly permissions?: Parameters<typeof access>[0]
  /** نشست پیش از سوار کردن خوانده نشود */
  readonly signedOut?: boolean
}

export interface TestApp {
  readonly server: FakeServer
  readonly api: HkApi
  readonly gate: AuthGate
  readonly router: Router
  readonly queries: QueryClient
  readonly i18n: HkI18n
  /** `mount(Page, { global: { plugins } })` */
  readonly plugins: Plugin[]
}

const NOTHING: RouteRecordRaw = { path: '/:rest(.*)*', component: { render: () => null } }

/** همان سیم‌کشی `main.ts` با سرور ساختگی، بی تکرار و بی صبر. */
export async function createTestApp(options: TestAppOptions = {}): Promise<TestApp> {
  const server = options.server ?? new FakeServer()
  if (options.signedOut !== true) {
    // تعریف خود آزمون برنده است، پس این‌ها پشت آن می‌مانند
    const defaults = new FakeServer()
      .on('GET /me', aMe())
      .on('GET /core/members/:id/effective-permissions', access(options.permissions ?? []))
    server.fallback(defaults)
  }
  const gate = createAuthGate()
  const api = createApi({
    client: { app: 'web', version: '2026.11.0' },
    gate,
    locale: () => 'fa-IR',
    baseUrl: 'https://sample.test',
    fetch: server.fetch,
    retry: { attempts: 1 },
  })
  const router = createRouter({ history: createMemoryHistory(), routes: [...(options.routes ?? []), NOTHING] })
  await router.push(options.at ?? '/')
  const queries = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const i18n = createHkI18n()
  const pinia = createPinia()
  const provide: Plugin = {
    install(app) {
      app.provide(API_KEY, api)
      app.provide(GATE_KEY, gate)
    },
  }
  const plugins: Plugin[] = [provide, pinia, router, i18n, [VueQueryPlugin, { queryClient: queries }] as never]
  const host = createApp({})
  host.use(provide).use(pinia)
  setActivePinia(pinia)
  if (options.signedOut !== true) await host.runWithContext(() => useSession(pinia).load())
  return { server, api, gate, router, queries, i18n, plugins }
}

/** یک صفحه یا پنجره را با همان سیم‌کشی سوار می‌کند؛ `view` همان چیزی را می‌بیند که کاربر می‌بیند. */
export async function open(page: Component, options: TestAppOptions & { props?: Record<string, unknown> } = {}) {
  const { props = {}, ...rest } = options
  const app = await createTestApp(rest)
  const mounted = mount(page, { props, attachTo: document.body, global: { plugins: app.plugins } })
  // پنجره‌ها با Teleport واقعی در پایان body هستند، پس جست‌وجو در همهٔ سند است
  const screen = new DOMWrapper(document.body)
  const view = {
    get: <T extends Element>(selector: string) => screen.get<T>(selector),
    find: <T extends Element>(selector: string) => screen.find<T>(selector),
    findAll: (selector: string) => screen.findAll(selector),
    text: () => screen.text(),
    emitted: (event: string) => mounted.emitted(event),
    setProps: (changes: Record<string, unknown>) => mounted.setProps(changes),
    unmount: () => mounted.unmount(),
  }
  await flushPromises()
  const button = (name: string) => {
    const found = view.findAll('button').find((one) => (one.attributes('aria-label') ?? one.text()).trim() === name)
    if (found === undefined) throw new Error(`no button named «${name}» in: ${view.text()}`)
    return found
  }
  /** فیلد از روی برچسبش، همان‌طور که صفحه‌خوان پیدایش می‌کند */
  const field = (label: string) => {
    const found = view.findAll('label').find((one) => one.text().replace(/\s*\*$/u, '') === label)
    if (found === undefined) throw new Error(`no field named «${label}» in: ${view.text()}`)
    return view.get<HTMLInputElement>(`[id="${found.attributes('for') ?? ''}"]`)
  }
  const press = async (name: string) => {
    await button(name).trigger('click')
    await flushPromises()
  }
  const send = async () => {
    await view.get('form').trigger('submit')
    await flushPromises()
  }
  return { ...app, view, button, field, press, send, text: () => view.text() }
}

import {
  API_KEY,
  GATE_KEY,
  createApi,
  createAuthGate,
  useSession,
  watchOtherTabs,
  type AuthGate,
  type HkApi,
} from '@hk/auth'
import type { HkI18n } from '@hk/i18n'
import type { HkFetch } from '@hk/api-client'
import { VueQueryPlugin, type QueryClient } from '@tanstack/vue-query'
import { createPinia } from 'pinia'
import type { App } from 'vue'
import type { Router, RouterHistory } from 'vue-router'
import { createAppRouter } from '../router/index.ts'
import { createQueries } from './queries.ts'

export interface WebApp {
  readonly api: HkApi
  readonly gate: AuthGate
  readonly queries: QueryClient
  readonly router: Router
}

/** سیم‌کشی برنامه؛ آزمون‌ها `fetch` و `history` خودشان را می‌دهند. */
export function installWebApp(app: App, options: { i18n: HkI18n; fetch?: HkFetch; history?: RouterHistory }): WebApp {
  const gate = createAuthGate()
  const { i18n, history, ...rest } = options
  const api = createApi({
    client: { app: 'web', version: __HK_VERSION__ },
    gate,
    locale: () => (i18n.global.locale.value === 'en' ? 'en-US' : 'fa-IR'),
    ...rest,
  })
  const queries = createQueries()
  app.provide(API_KEY, api).provide(GATE_KEY, gate)
  app.use(createPinia()).use(i18n).use(VueQueryPlugin, { queryClient: queries })
  const router = createAppRouter(app, history)
  app.use(router)
  return { api, gate, queries, router }
}

/**
 * نشستی که در زبانهٔ دیگر بسته یا عوض شده: صفحه از نو بار می‌شود تا دادهٔ آدم پیشین در حافظه نماند (INV-SEC-05). نشستی که خودش تمام
 * شده پنجرهٔ ورود دوباره می‌آورد و وقتی همان آدم در یک زبانه وارد شود پنجرهٔ زبانه‌های دیگر هم بسته می‌شود.
 */
export function followSession(app: App, gate: AuthGate, reload: () => void = () => location.reload()): () => void {
  const session = app.runWithContext(() => useSession())
  const unreachable = (): void => undefined // قطعی شبکه؛ بار بعد دوباره می‌پرسد
  return watchOtherTabs({
    changed: () => {
      session.isStillMine().then((mine) => {
        if (!mine) reload()
        else if (gate.challenge.value === 'sign-in') gate.settle(true)
      }, unreachable)
    },
    seen: () => {
      const before = session.me?.id
      if (before === undefined) return
      session.load().then(() => {
        if (session.me?.id !== before) reload()
      }, unreachable)
    },
  })
}

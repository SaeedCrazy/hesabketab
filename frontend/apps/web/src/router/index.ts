import type { App } from 'vue'
import { createRouter, createWebHistory, type Router, type RouteRecordRaw } from 'vue-router'
import { accountingRoutes } from '../modules/accounting/routes.ts'
import { authRoutes } from '../modules/auth/routes.ts'
import UnreachablePage from '../modules/errors/UnreachablePage.vue'
import { homeRoutes } from '../modules/home/routes.ts'
import { profileRoutes } from '../modules/profile/routes.ts'
import { settingsRoutes } from '../modules/settings/routes.ts'
import { guard } from './guard.ts'

/**
 * هر ماژول فایل route تنبل خودش را دارد؛ `meta.permission` با `can()` سنجیده می‌شود و منو از همان meta ساخته می‌شود
 * (۰۱ §۵-۲۳-۳). صفحه‌ای که هنوز ساخته نشده این‌جا و در منو نیست.
 */
export const routes: RouteRecordRaw[] = [
  ...homeRoutes,
  ...accountingRoutes,
  ...settingsRoutes,
  ...profileRoutes,
  ...authRoutes,
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('../modules/errors/NotFoundPage.vue'),
    meta: { audience: 'anyone', layout: 'blank', titleKey: 'shell.notFound.title' },
  },
  {
    // نشانی همان می‌ماند که کاربر باز کرده است؛ نگهبان با `pathMatch` به این‌جا می‌فرستد
    path: '/:pathMatch(.*)*',
    name: 'forbidden',
    component: () => import('../modules/errors/ForbiddenPage.vue'),
    meta: { titleKey: 'shell.forbidden.title' },
  },
  {
    path: '/unreachable',
    name: 'unreachable',
    component: UnreachablePage, // با خود برنامه می‌آید، چون وقتی لازم است که شبکه نیست
    meta: { audience: 'anyone', layout: 'blank', titleKey: 'shell.unreachable.title' },
  },
]

/** پس از انتشار نسخهٔ تازه فایل صفحهٔ قدیمی دیگر نیست، یا شبکه همان لحظه قطع است */
const LOST_CHUNK =
  /dynamically imported module|importing a module script failed|error loading dynamically|unable to preload css/iu
/** مسیر صفحه‌ای که برایش یک بار از نو بار کرده‌ایم؛ نه نشانی کامل، که بخش بعد از `#` آن می‌تواند توکن دعوت باشد */
const RELOADED = 'hk.reloaded'

function reloadedFor(): string | null {
  try {
    return sessionStorage.getItem(RELOADED)
  } catch {
    return null
  }
}

/** بی حافظه نمی‌شود فهمید که این دومین بار است، پس `false`: از نو بار نمی‌شود تا دور بی‌پایان نسازد */
function markReloaded(path: string | null): boolean {
  try {
    if (path === null) sessionStorage.removeItem(RELOADED)
    else sessionStorage.setItem(RELOADED, path)
    return true
  } catch {
    return false
  }
}

/** یک بار کل برنامه را با نسخهٔ تازه‌اش می‌خواند. `false` یعنی فایده‌ای ندارد: شبکه قطع است یا یک بار امتحان شده است. */
export function reloadOnce(to: { path: string; fullPath: string }, page: Location = window.location): boolean {
  if (!navigator.onLine || reloadedFor() === to.path || !markReloaded(to.path)) return false
  // رفتن به همان نشانی با `#` فقط جابه‌جایی درون صفحه است و چیزی را از نو بار نمی‌کند
  if (to.fullPath === page.pathname + page.search + page.hash) page.reload()
  else page.assign(to.fullPath)
  return true
}

export function createAppRouter(app: App, history = createWebHistory(import.meta.env.BASE_URL)): Router {
  const router = createRouter({ history, routes, scrollBehavior: (_to, _from, saved) => saved ?? { top: 0 } })
  router.beforeEach(guard(app))
  router.onError((error, to) => {
    if (!(error instanceof Error) || !LOST_CHUNK.test(error.message) || reloadOnce(to)) return
    // بی این، صفحه سفید می‌ماند. بخش بعد از `#` در پرسش نمی‌رود
    const next = router.resolve({ path: to.path, query: to.query }).fullPath
    void router.push({ name: 'unreachable', query: { next } })
  })
  router.afterEach((to, _from, failure) => {
    if (failure === undefined && to.name !== 'unreachable' && reloadedFor() !== null) markReloaded(null)
  })
  return router
}

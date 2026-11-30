import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import LoginPage from '../modules/auth/LoginPage.vue'
import { ledgerRoutes } from '../modules/ledger/routes.ts'
import { useSessionStore } from '../stores/session.ts'

/**
 * مسیرها: هر ماژول فایل route تنبل خودش را دارد؛ `meta.permission` در فاز ۱ با `can()` بررسی می‌شود و منو از
 * meta ساخته می‌شود (۰۱ §۵-۲۳-۳). صفحهٔ ورود مسیر اول است و در bundle ورودی می‌ماند (بودجهٔ ۵-۲۳-۹).
 */
export const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: 'login',
    component: LoginPage,
    meta: { public: true, layout: 'blank', titleKey: 'auth.login.title' },
  },
  {
    path: '/',
    name: 'home',
    component: () => import('../modules/home/HomePage.vue'),
    meta: { titleKey: 'home.dashboard.title', nav: { section: 'daily', labelKey: 'shell.nav.home', order: 1 } },
  },
  ...ledgerRoutes,
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('../modules/errors/NotFoundPage.vue'),
    meta: { public: true, layout: 'blank', titleKey: 'errors.notFound.title' },
  },
]

export function createAppRouter() {
  const router = createRouter({ history: createWebHistory(import.meta.env.BASE_URL), routes })
  router.beforeEach((to) => {
    const session = useSessionStore()
    if (!to.meta.public && !session.isSignedIn) return { name: 'login', query: { next: to.fullPath } }
    if (to.name === 'login' && session.isSignedIn) return { name: 'home' }
    return true
  })
  return router
}

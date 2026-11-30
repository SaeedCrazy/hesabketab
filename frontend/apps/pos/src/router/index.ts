import { createRouter, createWebHistory } from 'vue-router'
import RegisterPage from '../modules/register/RegisterPage.vue'

/** صندوق زیر `/pos/` از همان origin (scope جدای service worker؛ ۰۱ §۵-۲۳-۱) */
export function createPosRouter() {
  return createRouter({
    history: createWebHistory(import.meta.env.BASE_URL),
    routes: [
      { path: '/', name: 'register', component: RegisterPage, meta: { titleKey: 'pos.register.title' } },
      {
        path: '/:pathMatch(.*)*',
        name: 'not-found',
        component: () => import('../modules/errors/NotFoundPage.vue'),
        meta: { titleKey: 'errors.notFound.title' },
      },
    ],
  })
}

import { House } from '@lucide/vue'
import type { RouteRecordRaw } from 'vue-router'

export const homeRoutes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'home',
    component: () => import('./HomePage.vue'),
    meta: {
      titleKey: 'home.dashboard.title',
      company: true,
      nav: { section: 'daily', labelKey: 'shell.nav.home', order: 0, icon: House },
    },
  },
]

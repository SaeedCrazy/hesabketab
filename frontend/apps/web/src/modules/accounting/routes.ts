import { CalendarRange, Layers, ListTree, Route } from '@lucide/vue'
import type { RouteRecordRaw } from 'vue-router'
import { ID } from '../../composables/route-id.ts'

/** نشانی این صفحه‌ها در پاسخ‌های سرور هم هست (کارهای راه‌اندازی و خطای «حساب پیش‌فرض کم است»)؛ عوض نشوند. */
export const accountingRoutes: RouteRecordRaw[] = [
  {
    path: '/settings/accounting/chart',
    name: 'chart',
    component: () => import('./ChartPage.vue'),
    meta: {
      titleKey: 'accounting.chart.title',
      permission: 'ledger.account.read',
      company: true,
      nav: { section: 'accounting', labelKey: 'shell.nav.chart', order: 10, icon: ListTree },
    },
  },
  {
    path: '/settings/accounting/dimensions',
    name: 'dimensions',
    component: () => import('./DimensionsPage.vue'),
    meta: {
      titleKey: 'accounting.dimensions.title',
      permission: 'ledger.dimension.read',
      company: true,
      nav: { section: 'accounting', labelKey: 'shell.nav.dimensions', order: 20, icon: Layers },
    },
  },
  {
    path: '/settings/accounting/fiscal-years',
    name: 'fiscal-years',
    component: () => import('./FiscalYearsPage.vue'),
    meta: {
      titleKey: 'accounting.years.title',
      permission: 'ledger.fiscal.read',
      company: true,
      nav: { section: 'accounting', labelKey: 'shell.nav.fiscalYears', order: 30, icon: CalendarRange },
    },
  },
  {
    path: `/settings/accounting/fiscal-years/${ID}`,
    name: 'fiscal-year',
    component: () => import('./FiscalYearPage.vue'),
    meta: { titleKey: 'accounting.year.title', permission: 'ledger.fiscal.read', company: true },
  },
  {
    path: '/settings/accounting/mapping',
    name: 'mapping',
    component: () => import('./MappingPage.vue'),
    meta: {
      titleKey: 'accounting.mapping.title',
      permission: 'ledger.mapping.read',
      company: true,
      nav: { section: 'accounting', labelKey: 'shell.nav.mapping', order: 40, icon: Route },
    },
  },
]

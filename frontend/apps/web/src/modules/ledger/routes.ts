import type { RouteRecordRaw } from 'vue-router'

export const ledgerRoutes: RouteRecordRaw[] = [
  {
    path: '/ledger/journal',
    name: 'ledger-journal',
    component: () => import('./JournalPage.vue'),
    meta: {
      titleKey: 'ledger.journal.title',
      permission: 'ledger.voucher.read',
      nav: { section: 'accounting', labelKey: 'shell.nav.journal', order: 1 },
    },
  },
]

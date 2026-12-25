import type { Locator, Page } from '@playwright/test'

/** صفحه‌های برنامه و چیزی که پس از رسیدن داده دیده می‌شود. هر صفحهٔ تازه این‌جا هم می‌آید و همهٔ آزمون‌های سراسری را می‌گذراند. */
export interface AppPage {
  path: string
  ready: (page: Page) => Locator
}

const row = (page: Page): Locator => page.getByRole('row').nth(1)
const button =
  (name: string | RegExp) =>
  (page: Page): Locator =>
    page.getByRole('button', { name, exact: typeof name === 'string' }).first()

export const PAGES: readonly AppPage[] = [
  { path: '/', ready: (page) => page.getByText('راه‌اندازی کسب‌وکار') },
  { path: '/profile', ready: (page) => page.getByRole('textbox', { name: 'نام', exact: true }) },
  { path: '/profile/security', ready: button('خاموش کردن رمزساز') },
  { path: '/profile/sessions', ready: (page) => page.getByText('همین دستگاه') },
  { path: '/profile/notifications', ready: (page) => page.getByRole('checkbox').first() },
  { path: '/notifications', ready: (page) => page.getByRole('radiogroup').first() },
  { path: '/businesses', ready: button(/^باز کردن/u) },
  { path: '/settings/members', ready: row },
  { path: '/settings/roles', ready: row },
  { path: '/settings/companies', ready: button('ساخت شرکت') },
  { path: '/settings/general', ready: (page) => page.getByRole('textbox', { name: 'شروع کار' }) },
  { path: '/settings/approvals', ready: button('ساخت قاعدهٔ تأیید') },
  { path: '/settings/export', ready: button('ساختن خروجی') },
  { path: '/settings/accounting/chart', ready: button('۱ دارایی‌های جاری') },
  { path: '/settings/accounting/dimensions', ready: button('نوع تازه') },
  { path: '/settings/accounting/fiscal-years', ready: row },
  { path: '/settings/accounting/mapping', ready: (page) => page.getByRole('heading', { level: 2 }).first() },
]

import AxeBuilder from '@axe-core/playwright'
import { expect, test as base, type Page } from '@playwright/test'

/**
 * fixture مشترک E2E، برای همهٔ برگه‌های یک آزمون:
 * - هر درخواست به origin دیگر شکست می‌خورد و ثبت می‌شود (صفر اسکریپت، فونت یا CDN خارجی؛ INV-ARCH-10)؛ زیردامنه‌های
 *   `localhost` با همان درگاه، کسب‌وکارهای دیگر همین نصب‌اند،
 * - خطای صفحه، خطای console، نقض CSP و پاسخ ۵۰۰ سرور جمع می‌شوند و پایان هر آزمون باید خالی باشند؛ پاسخ ۴۰۰ یک API
 *   حرف سرور به صفحه است و خود آزمون می‌گوید صفحه با آن چه کرد،
 * - `axe()` بررسی WCAG 2.2 AA با @axe-core/playwright؛ هیچ تخلف جدی یا بحرانی مجاز نیست (۰۱ §۵-۲۳-۱۰).
 */
export interface HkFixtures {
  problems: string[]
  axe: (page: Page, label: string) => Promise<void>
}

const isApi = (url: string): boolean => /^https?:\/\/[^/]+\/api\//u.test(url)

export const test = base.extend<HkFixtures>({
  problems: async ({ context, baseURL }, use) => {
    const problems: string[] = []
    const home = new URL(baseURL ?? 'http://127.0.0.1')
    const isOurs = (url: URL): boolean =>
      url.origin === home.origin ||
      (home.hostname.endsWith('.localhost') && url.hostname.endsWith('.localhost') && url.port === home.port)
    await context.route('**/*', async (route) => {
      const url = new URL(route.request().url())
      if (!isOurs(url) && url.protocol !== 'data:' && url.protocol !== 'blob:') {
        problems.push(`external request: ${url.href}`)
        await route.abort('blockedbyclient')
      } else {
        await route.continue()
      }
    })
    await context.addInitScript(() => {
      document.addEventListener('securitypolicyviolation', (e) => {
        console.error(`csp: ${e.violatedDirective} ${e.blockedURI}`)
      })
    })
    context.on('weberror', (e) => problems.push(`pageerror: ${e.error().message}`))
    context.on('console', (m) => {
      const refused = m.text().startsWith('Failed to load resource') && isApi(m.location().url)
      if (m.type() === 'error' && !refused) problems.push(`console.error: ${m.text()}`)
    })
    context.on('response', (r) => {
      if (isApi(r.url()) && r.status() >= 500) problems.push(`${String(r.status())}: ${r.url()}`)
    })
    await use(problems)
    expect(problems).toEqual([])
  },
  // eslint-disable-next-line no-empty-pattern -- Playwright فقط الگوی شیء را برای fixture بی‌وابستگی می‌پذیرد
  axe: async ({}, use) => {
    await use(async (page, label) => {
      const result = await new AxeBuilder({ page })
        .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice'])
        .analyze()
      const blocking = result.violations
        .filter((v) => v.impact === 'serious' || v.impact === 'critical')
        .map(
          (v) =>
            `${label}: [${v.impact ?? ''}] ${v.id} — ${v.nodes
              .map((n) => n.target.join(' '))
              .slice(0, 3)
              .join(' | ')}`,
        )
      expect(blocking, `axe serious/critical on ${label}`).toEqual([])
    })
  },
})

export { expect }

/** ارقام نمایشی مبلغ و تاریخ: فقط رقم فارسی و جداکننده‌های عربی، بی رقم ASCII */
export const PERSIAN_NUMBER = /^[\u{06F0}-\u{06F9}\u{066C}\u{066B}()\u{2212}/\s]+$/u
export const ASCII_DIGIT = /[0-9]/u

export async function expectRtlDocument(page: Page): Promise<void> {
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  await expect(page.locator('html')).toHaveAttribute('lang', 'fa')
  expect(await page.evaluate(() => getComputedStyle(document.body).direction)).toBe('rtl')
}

export async function expectNoHorizontalOverflow(page: Page): Promise<void> {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  )
  expect(overflow).toBeLessThanOrEqual(0)
}

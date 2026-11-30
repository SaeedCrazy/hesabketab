import AxeBuilder from '@axe-core/playwright'
import { expect, test as base, type Page } from '@playwright/test'

/**
 * fixture مشترک E2E:
 * - هر درخواست به origin دیگر شکست می‌خورد و ثبت می‌شود (صفر اسکریپت، فونت یا CDN خارجی؛ INV-ARCH-10)،
 * - خطای صفحه، خطای console و نقض CSP جمع می‌شوند و پایان هر آزمون باید خالی باشند،
 * - `axe()` بررسی WCAG 2.2 AA با @axe-core/playwright؛ هیچ تخلف جدی یا بحرانی مجاز نیست (۰۱ §۵-۲۳-۱۰).
 */
export interface HkFixtures {
  problems: string[]
  axe: (page: Page, label: string) => Promise<void>
}

export const test = base.extend<HkFixtures>({
  problems: async ({ page, baseURL }, use) => {
    const problems: string[] = []
    const origin = new URL(baseURL ?? 'http://127.0.0.1').origin
    await page.route('**/*', async (route) => {
      const url = new URL(route.request().url())
      if (url.origin !== origin && url.protocol !== 'data:' && url.protocol !== 'blob:') {
        problems.push(`external request: ${url.href}`)
        await route.abort('blockedbyclient')
      } else {
        await route.continue()
      }
    })
    await page.addInitScript(() => {
      document.addEventListener('securitypolicyviolation', (e) => {
        ;(window as unknown as { __cspViolations?: string[] }).__cspViolations ??= []
        ;(window as unknown as { __cspViolations: string[] }).__cspViolations.push(
          `${e.violatedDirective} ${e.blockedURI}`,
        )
      })
    })
    page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`))
    page.on('console', (m) => {
      if (m.type() === 'error') problems.push(`console.error: ${m.text()}`)
    })
    await use(problems)
    const csp = await page
      .evaluate(() => (window as unknown as { __cspViolations?: string[] }).__cspViolations ?? [])
      .catch(() => [])
    expect([...problems, ...csp.map((v) => `csp: ${v}`)]).toEqual([])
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

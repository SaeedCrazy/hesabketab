import { expect, test } from '../../fixtures/hk.ts'

/**
 * شبیه‌سازی سطح API موتور Chromium 88 روی build سازگار: پیش از بارگذاری، APIهایی که پس از ۸۸ آمده‌اند حذف می‌شوند؛
 * برنامه باید بی هیچ خطایی بالا بیاید و جریان فروش کار کند، و polyfillهای پیکربندی‌شده باید آن‌ها را برگردانند.
 * (قابلیت‌های CSS را نمی‌توان در Chromium جدید حذف کرد؛ آن بخش را اسکنر build می‌سنجد. اجرای واقعی روی
 * Chromium 88 و AVD با WebView 88 job جدای CI است؛ ADR 0005.) @compat-only
 */
test.describe('pos: Chromium 88 API surface @compat-only', () => {
  test('boots and sells with post-88 APIs removed', async ({ page, problems }) => {
    void problems
    await page.addInitScript(() => {
      const kill = (obj: object, key: string) => {
        try {
          Object.defineProperty(obj, key, { value: undefined, configurable: true, writable: true })
          Reflect.deleteProperty(obj, key)
        } catch {
          // ویژگی غیرقابل‌پیکربندی: نادیده
        }
      }
      const g = globalThis as unknown as Record<string, unknown>
      kill(Array.prototype, 'at') // 92
      kill(String.prototype, 'at') // 92
      kill(Object, 'hasOwn') // 93
      kill(Array.prototype, 'findLast') // 97
      kill(Array.prototype, 'findLastIndex') // 97
      kill(Array.prototype, 'toSorted') // 110
      kill(Array.prototype, 'toReversed') // 110
      kill(Array.prototype, 'toSpliced') // 110
      kill(Array.prototype, 'with') // 110
      kill(Object, 'groupBy') // 117
      kill(Promise, 'withResolvers') // 119
      kill(Array, 'fromAsync') // 121
      kill(String.prototype, 'isWellFormed') // 111
      kill(g, 'structuredClone') // 98
      if (typeof crypto !== 'undefined') kill(Object.getPrototypeOf(crypto) as object, 'randomUUID') // 92
      kill(AbortSignal, 'timeout') // 103
      ;(g as { __hkRemoved?: boolean }).__hkRemoved =
        typeof Object.hasOwn === 'undefined' && typeof [].toSorted === 'undefined'
    })
    await page.goto('./')
    expect(await page.evaluate(() => (globalThis as unknown as { __hkRemoved?: boolean }).__hkRemoved)).toBe(true)
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('صندوق فروش')
    // polyfillهای پیکربندی‌شده دوباره نصب شده‌اند
    expect(await page.evaluate(() => [typeof [].toSorted, typeof [].toReversed, typeof [].toSpliced])).toEqual([
      'function',
      'function',
      'function',
    ])
    await page.locator('[data-product="cappuccino"]').click()
    await page.locator('[data-product="croissant"]').click()
    await expect(page.getByTestId('total')).toContainText('۱٬۹۶۹٬۰۰۰')
    await page.getByTestId('pay').click()
    await page.getByTestId('confirm-sale').click()
    await expect(page.getByText('سبد خالی است')).toBeVisible()
  })
})

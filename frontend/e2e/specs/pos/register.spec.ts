import { PERSIAN_NUMBER, expect, expectRtlDocument, test } from '../../fixtures/hk.ts'

/**
 * صندوق در دو build: `pos-compat` (ردهٔ B، artifact واقعی؛ Chromium 88) و `pos-modern` (مرجع ردهٔ A).
 * آزمون‌های برچسب‌خورده با @compat-only فقط روی build سازگار اجرا می‌شوند.
 */
test.describe('pos: register shell', () => {
  test('renders RTL, Persian, accessible, with ≥44px touch targets', async ({ page, problems, axe }) => {
    void problems
    await page.goto('./')
    await expectRtlDocument(page)
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('صندوق فروش')
    await expect(page.locator('html')).toHaveAttribute('data-fx', 'lite')
    await axe(page, 'register (empty cart)')
    await page.locator('[data-product="espresso"]').click()
    await axe(page, 'register (with cart)')
    const sizes = await page
      .locator('aside button')
      .evaluateAll((els) => els.map((e) => e.getBoundingClientRect()).map((r) => Math.min(r.width, r.height)))
    expect(sizes.length).toBeGreaterThan(3)
    for (const s of sizes) expect(s).toBeGreaterThanOrEqual(44)
  })

  test('sale flow: exact totals with truncated VAT, payment and change in Persian digits', async ({
    page,
    problems,
  }) => {
    void problems
    await page.goto('./')
    await page.locator('[data-product="espresso"]').click()
    await page.locator('[data-product="espresso"]').click()
    await page.locator('[data-product="lemonade"]').click()
    await expect(page.getByTestId('subtotal')).toHaveText('۲٬۴۸۰٬۰۰۰')
    await expect(page.getByTestId('vat')).toHaveText('۲۴۸٬۰۰۰')
    await expect(page.getByTestId('total')).toContainText('۲٬۷۲۸٬۰۰۰')
    for (const text of await page.locator('aside bdi.num').allInnerTexts()) expect(text, text).toMatch(PERSIAN_NUMBER)
    await page.getByTestId('pay').click()
    const dialog = page.getByRole('dialog', { name: 'پرداخت' })
    await expect(dialog).toBeVisible()
    const received = dialog.getByLabel('مبلغ دریافتی')
    await received.fill('۳۰۰۰۰۰۰')
    await received.blur()
    await expect(page.getByTestId('change')).toContainText('۲۷۲٬۰۰۰')
    await received.fill('1000')
    await received.blur()
    await expect(dialog.getByRole('alert')).toHaveText('مبلغ دریافتی کمتر از قابل پرداخت است.')
    await received.fill('۲٬۷۲۸٬۰۰۰')
    await received.blur()
    await page.getByTestId('confirm-sale').click()
    await expect(dialog).toBeHidden()
    await expect(page.locator('[aria-live="polite"]')).toContainText('فروش ثبت شد')
    await expect(page.getByText('سبد خالی است')).toBeVisible()
  })

  test('shows the offline state', async ({ page, context, problems }) => {
    void problems
    await page.goto('./')
    await expect(page.getByTestId('network-status')).toHaveText(/برخط/u)
    await context.setOffline(true)
    await expect(page.getByTestId('network-status')).toHaveText(/آفلاین/u)
    await context.setOffline(false)
  })

  test('styles survive the tier-B pipeline (brand button, font, no layers) @compat-only', async ({
    page,
    problems,
  }) => {
    void problems
    await page.goto('./')
    await page.locator('[data-product="latte"]').click()
    const pay = page.getByTestId('pay')
    expect(await pay.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe('rgb(214, 58, 12)')
    expect(await pay.evaluate((el) => getComputedStyle(el).color)).toBe('rgb(255, 255, 255)')
    expect(
      await pay.evaluate((el) => getComputedStyle(el).minHeight === '48px' || el.getBoundingClientRect().height >= 48),
    ).toBe(true)
    expect(await page.evaluate(async () => (await document.fonts.ready, document.fonts.check('16px Vazirmatn')))).toBe(
      true,
    )
    const css = await page.evaluate(async () => {
      const link = document.querySelector<HTMLLinkElement>('link[rel="stylesheet"]')
      return link ? await (await fetch(link.href)).text() : ''
    })
    expect(css).not.toContain('@layer')
    expect(css).not.toMatch(/color-mix|oklch|::file-selector-button/u)
    const scripts = await page.locator('script[src]').evaluateAll((els) => els.map((e) => (e as HTMLScriptElement).src))
    expect(scripts[0]).toMatch(/polyfills-/u)
  })
})

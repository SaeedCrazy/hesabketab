import { ASCII_DIGIT, PERSIAN_NUMBER, expectNoHorizontalOverflow, expectRtlDocument } from '../../fixtures/hk.ts'
import { button, enter, expect, field, menu, test } from '../../fixtures/web.ts'
import { PAGES } from '../../fixtures/pages.ts'

test.describe('web: Persian, right to left, on phone and desktop', () => {
  test('login: RTL document, own font, errors wired to their fields', async ({ page, problems }) => {
    void problems
    await page.goto('/')
    await expect(page).toHaveURL(/\/login$/u)
    await expectRtlDocument(page)
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('ورود به حساب‌کتاب')
    await expect(page).toHaveTitle('ورود به حساب‌کتاب | حساب‌کتاب')
    expect(await page.evaluate(async () => (await document.fonts.ready, document.fonts.check('16px Vazirmatn')))).toBe(
      true,
    )
    await button(page, 'ورود').click()
    const name = field(page, 'شمارهٔ موبایل یا ایمیل')
    await expect(name).toHaveAttribute('aria-invalid', 'true')
    const describedBy = (await name.getAttribute('aria-describedby')) ?? ''
    await expect(page.locator(`[id="${describedBy}"]`)).toHaveText('پر کردن این فیلد لازم است.')
  })

  test('the menu is on the right and marks the current page', async ({ page, context, problems, stack }) => {
    void problems
    await enter(context, stack.session('owner'))
    await page.goto('/settings/members')
    const width = page.viewportSize()?.width ?? 0
    await expect(menu(page)).toBeVisible()
    expect((await menu(page).boundingBox())?.x ?? 0).toBeGreaterThan(width / 2)
    await expect(menu(page).getByRole('link', { name: 'اعضا' })).toHaveAttribute('aria-current', 'page')
  })

  test('phone: the menu opens from the start side and closes with Escape', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    await enter(context, stack.session('owner'))
    await page.setViewportSize({ width: 390, height: 800 })
    await page.goto('/')
    const opener = button(page, 'باز کردن منو')
    await expect(menu(page)).toBeHidden()
    await opener.click()
    await expect(menu(page)).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(menu(page)).toBeHidden()
    await expect(opener).toBeFocused()
    await opener.click()
    await menu(page).getByRole('link', { name: 'نقش‌ها' }).click()
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('نقش‌ها')
    await expect(menu(page)).toBeHidden()
  })

  // ۶۴۰ پیکسل همان ۱۲۸۰ با بزرگ‌نمایی ۲۰۰٪ است
  for (const width of [360, 640, 1280]) {
    test(`no page is wider than the screen at ${String(width)} px`, async ({ page, context, problems, stack }) => {
      void problems
      test.slow() // هفده صفحه پشت سر هم
      await enter(context, stack.session('owner'))
      await page.setViewportSize({ width, height: 800 })
      for (const { path, ready } of PAGES) {
        await page.goto(path)
        await expect(ready(page)).toBeVisible()
        await expectNoHorizontalOverflow(page)
      }
    })
  }

  test('the title of the page can be read on the narrowest phone', async ({ page, context, problems, stack }) => {
    void problems
    test.slow()
    await enter(context, stack.session('owner'))
    await page.setViewportSize({ width: 320, height: 640 })
    for (const { path, ready } of PAGES) {
      await page.goto(path)
      await expect(ready(page)).toBeVisible()
      const cut = await page.getByRole('heading', { level: 1 }).evaluate((title) => {
        const { top, bottom, left, right } = title.getBoundingClientRect()
        const beside = [...document.querySelectorAll('header button, header a')].filter((one) => {
          const box = one.getBoundingClientRect()
          return box.width > 0 && box.left < right && box.right > left && box.top < bottom && box.bottom > top
        })
        return {
          hidden:
            getComputedStyle(title).overflow !== 'visible' &&
            (title.scrollWidth > title.clientWidth || title.scrollHeight > title.clientHeight + 1),
          outside: left < 0 || right > innerWidth,
          beside: beside.length,
        }
      })
      expect(cut, path).toEqual({ hidden: false, outside: false, beside: 0 })
      await expectNoHorizontalOverflow(page)
    }
  })

  test('numbers and dates are Persian, tabular and stand in the right order', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    await enter(context, stack.session('owner'))
    await page.goto('/settings/accounting/fiscal-years')
    const table = page.getByRole('table')
    await expect(table.getByRole('row').nth(1)).toBeVisible()
    expect(await table.innerText()).not.toMatch(ASCII_DIGIT)
    await table.getByRole('link').first().click()
    await expect(page.getByRole('table').getByRole('row')).toHaveCount(13)
    const numbers = await page.getByRole('table').locator('.num').allInnerTexts()
    expect(numbers.length).toBeGreaterThan(20)
    for (const text of numbers) expect(text.replace(' تا ', ' '), text).toMatch(PERSIAN_NUMBER)
    const variant = await page
      .locator('.num')
      .first()
      .evaluate((el) => getComputedStyle(el).fontVariantNumeric)
    expect(variant).toContain('tabular-nums')
    // ارقام جدولی (R-09): دو عدد هم‌طول با رقم‌های متفاوت پهنای برابر دارند
    const widths = await page.evaluate(() =>
      ['۱۱۱٬۱۱۱', '۸۸۸٬۸۸۸', '۴۰۵٬۲۳۷'].map((text) => {
        const probe = document.createElement('bdi')
        probe.className = 'num'
        probe.dir = 'ltr'
        probe.textContent = text
        document.querySelector('main')?.append(probe)
        const { width } = probe.getBoundingClientRect()
        probe.remove()
        return width
      }),
    )
    expect(Math.max(...widths) - Math.min(...widths)).toBeLessThan(0.5)
  })

  test('the theme button switches light and dark and remembers it', async ({ page, context, problems, stack }) => {
    void problems
    await enter(context, stack.session('owner'))
    await page.goto('/')
    const html = page.locator('html')
    await expect(html).toHaveAttribute('data-theme', /dark|light/u)
    const second = (await html.getAttribute('data-theme')) === 'light' ? 'dark' : 'light'
    await page.getByTestId('theme-toggle').click()
    await expect(html).toHaveAttribute('data-theme', second)
    await page.reload()
    await expect(html).toHaveAttribute('data-theme', second)
  })

  test('English: the page turns left to right and the dates stay Jalali', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const { session } = await stack.newcomer('الهام نمونه', ['accountant', 'member'], 'factor')
    await enter(context, session)
    await page.goto('/profile')
    await page.getByRole('combobox', { name: 'زبان برنامه' }).selectOption('en-US')
    await button(page, 'ذخیره').click()
    await expect(page.locator('html')).toHaveAttribute('lang', 'en')
    await expect(page.locator('html')).toHaveAttribute('dir', 'ltr')
    await page.goto('/settings/accounting/fiscal-years')
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Fiscal years and periods')
    await expect(page.getByRole('table').getByRole('row').nth(1)).toContainText(/14\d\d\/01\/01/u)
  })
})

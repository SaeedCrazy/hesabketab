import type { Page } from '@playwright/test'
import {
  ASCII_DIGIT,
  PERSIAN_NUMBER,
  expect,
  expectNoHorizontalOverflow,
  expectRtlDocument,
  test,
} from '../../fixtures/hk.ts'

/** نشست فاز ۰ فقط در حافظه است؛ پس پس از ورود، ناوبری با پیوندهای درون برنامه است نه page.goto */
async function openJournal(page: Page): Promise<void> {
  await page.getByRole('link', { name: 'دفتر روزنامه', exact: true }).click()
  await expect(page.getByTestId('journal-table')).toBeVisible()
}

async function signIn(page: Page): Promise<void> {
  await page.goto('/')
  await expect(page).toHaveURL(/\/login/u)
  await page.getByLabel('نام کاربری').fill('admin')
  await page.getByLabel('رمز عبور').fill('secret')
  await page.getByRole('button', { name: 'ورود', exact: true }).click()
  await expect(page.getByRole('navigation', { name: 'منوی اصلی' })).toBeVisible()
}

test.describe('web: login, shell, ledger table', () => {
  test('login screen is Persian, RTL, self-hosted and accessible', async ({ page, problems, axe }) => {
    void problems
    await page.goto('/')
    await expect(page).toHaveURL(/\/login\?next=(?:%2F|\/)$/u)
    await expectRtlDocument(page)
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('ورود به حساب‌کتاب')
    await expect(page).toHaveTitle('ورود به حساب‌کتاب | حساب‌کتاب')
    expect(await page.evaluate(async () => (await document.fonts.ready, document.fonts.check('16px Vazirmatn')))).toBe(
      true,
    )
    await axe(page, 'login')
  })

  test('empty submit shows field errors wired with aria-invalid and aria-describedby', async ({ page, problems }) => {
    void problems
    await page.goto('/login')
    await page.getByRole('button', { name: 'ورود', exact: true }).click()
    const user = page.getByLabel('نام کاربری')
    await expect(user).toHaveAttribute('aria-invalid', 'true')
    const describedBy = (await user.getAttribute('aria-describedby')) ?? ''
    await expect(page.locator(`[id="${describedBy}"]`)).toHaveText('پر کردن این فیلد لازم است.')
  })

  test('the sidebar sits on the right (inline-start) and marks the current page', async ({ page, problems, axe }) => {
    void problems
    await signIn(page)
    const nav = await page.getByRole('navigation', { name: 'منوی اصلی' }).boundingBox()
    const width = page.viewportSize()?.width ?? 0
    expect(nav?.x ?? 0).toBeGreaterThan(width / 2)
    await openJournal(page)
    await expect(page.getByRole('link', { name: 'دفتر روزنامه', exact: true })).toHaveAttribute('aria-current', 'page')
    // تم اولیه از prefers-color-scheme می‌آید؛ هر دو تم با axe سنجیده می‌شوند
    const html = page.locator('html')
    const first = (await html.getAttribute('data-theme')) ?? ''
    expect(['dark', 'light']).toContain(first)
    await axe(page, `journal (${first})`)
    await page.getByTestId('theme-toggle').click()
    const second = first === 'light' ? 'dark' : 'light'
    await expect(html).toHaveAttribute('data-theme', second)
    await axe(page, `journal (${second})`)
  })

  test('ledger amounts and dates use Persian digits, separators and tabular figures', async ({ page, problems }) => {
    void problems
    await signIn(page)
    await openJournal(page)
    const table = page.getByTestId('journal-table')
    await expect(table.locator('tbody tr')).toHaveCount(10)
    const numbers = await table.locator('tbody bdi.num, tbody td.num').allInnerTexts()
    expect(numbers.length).toBeGreaterThan(30)
    for (const text of numbers) expect(text.trim(), text).toMatch(PERSIAN_NUMBER)
    expect(await table.innerText()).not.toMatch(ASCII_DIGIT)
    await expect(page.getByTestId('total-debit')).toHaveText('۵۰۱٬۰۰۰٬۰۰۰')
    await expect(page.getByTestId('total-credit')).toHaveText('۵۰۱٬۰۰۰٬۰۰۰')
    await expect(table.locator('tbody tr').first().locator('td').nth(1)).toHaveText('۱۴۰۵/۰۸/۱۰')
    // ارقام جدولی (R-09): دو مبلغ هم‌طول با رقم‌های متفاوت پهنای برابر دارند
    const widths = await page.evaluate(() => {
      const probe = (text: string) => {
        const el = document.createElement('bdi')
        el.className = 'num'
        el.dir = 'ltr'
        el.textContent = text
        document.querySelector('main')?.append(el)
        const w = el.getBoundingClientRect().width
        el.remove()
        return w
      }
      return [probe('۱۱۱٬۱۱۱'), probe('۸۸۸٬۸۸۸'), probe('۴۰۵٬۲۳۷')]
    })
    expect(Math.max(...widths) - Math.min(...widths)).toBeLessThan(0.5)
    const variant = await table
      .locator('tbody bdi.num')
      .first()
      .evaluate((el) => getComputedStyle(el).fontVariantNumeric)
    expect(variant).toContain('tabular-nums')
  })

  test('toman display is exact and search uses normalized Persian keys', async ({ page, problems }) => {
    void problems
    await signIn(page)
    await openJournal(page)
    await page.getByRole('radio', { name: 'تومان' }).click()
    await expect(page.getByTestId('total-debit')).toHaveText('۵۰٬۱۰۰٬۰۰۰')
    // ورودی با «ي» و «ك» عربی همان کلید جست‌وجوی فارسی است
    await page.getByTestId('journal-filter').fill('اجاره')
    await expect(page.getByTestId('journal-table').locator('tbody tr')).toHaveCount(2)
    await page.getByTestId('journal-filter').fill('نسيه')
    await expect(page.getByTestId('journal-table').locator('tbody tr')).toHaveCount(3)
    await page.getByTestId('journal-filter').fill('چیزی که نیست')
    await expect(page.getByText('سطری با این جست‌وجو پیدا نشد.')).toBeVisible()
  })

  test('voucher dialog: focus trap, Escape, validation and toast', async ({ page, problems, axe }) => {
    void problems
    await signIn(page)
    await openJournal(page)
    const opener = page.getByTestId('new-voucher')
    await opener.click()
    const dialog = page.getByRole('dialog', { name: 'سند جدید' })
    await expect(dialog).toBeVisible()
    await expect(dialog).toHaveAttribute('aria-modal', 'true')
    expect(await dialog.evaluate((d) => d.contains(document.activeElement))).toBe(true)
    for (let i = 0; i < 12; i++) await page.keyboard.press('Tab')
    expect(await dialog.evaluate((d) => d.contains(document.activeElement))).toBe(true)
    await axe(page, 'voucher dialog')
    await page.keyboard.press('Escape')
    await expect(dialog).toBeHidden()
    await expect(opener).toBeFocused()

    await opener.click()
    await dialog.getByRole('button', { name: 'ذخیره' }).click()
    await expect(dialog.getByLabel('تاریخ سند')).toHaveAttribute('aria-invalid', 'true')
    await expect(page.locator('[aria-live="assertive"]')).toContainText('فرم خطا دارد')
    await dialog.getByLabel('تاریخ سند').fill('۱۴۰۵/۹/۷')
    await dialog.getByLabel(/^مبلغ/u).fill('۱۲۳۴۵۶۷')
    await expect(dialog.getByLabel(/^مبلغ/u)).toHaveValue('۱٬۲۳۴٬۵۶۷')
    await dialog.getByLabel('شرح').fill('سند آزمایشی')
    await dialog.getByRole('button', { name: 'ذخیره' }).click()
    await expect(dialog).toBeHidden()
    await expect(page.locator('[aria-live="polite"]')).toContainText('پیش‌نویس محلی')
  })

  test('404 page and no horizontal overflow at 360px', async ({ page, problems, axe }) => {
    void problems
    await page.goto('/no/such/page')
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('صفحه پیدا نشد')
    await axe(page, '404')
    await page.setViewportSize({ width: 360, height: 740 })
    await expectNoHorizontalOverflow(page)
    await page.goto('/login')
    await expectNoHorizontalOverflow(page)
  })

  test('mobile: the menu drawer opens from the start side and closes with Escape', async ({ page, problems, axe }) => {
    void problems
    await page.setViewportSize({ width: 390, height: 800 })
    await page.goto('/login')
    await page.getByLabel('نام کاربری').fill('admin')
    await page.getByLabel('رمز عبور').fill('secret')
    await page.getByRole('button', { name: 'ورود', exact: true }).click()
    const menuButton = page.getByRole('button', { name: 'باز کردن منو' })
    await expect(menuButton).toBeVisible()
    await expect(page.getByRole('navigation', { name: 'منوی اصلی' })).toBeHidden()
    await menuButton.click()
    await expect(page.getByRole('navigation', { name: 'منوی اصلی' })).toBeVisible()
    await axe(page, 'mobile drawer')
    await page.keyboard.press('Escape')
    await expect(page.getByRole('navigation', { name: 'منوی اصلی' })).toBeHidden()
    await expect(menuButton).toBeFocused()
    await menuButton.click()
    await openJournal(page)
    await expectNoHorizontalOverflow(page)
  })
})

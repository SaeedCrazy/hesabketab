import type { Page } from '@playwright/test'
import { totpCode, totpStep } from '../../stack/totp.ts'
import { button, enter, expect, field, menu, test } from '../../fixtures/web.ts'

async function withPassword(page: Page, name: string, password: string): Promise<void> {
  await field(page, 'شمارهٔ موبایل یا ایمیل').fill(name)
  await field(page, 'رمز عبور').fill(password)
  await button(page, 'ورود').click()
}
/** آنچه مرورگر پس از بستن برگه هم نگه می‌دارد */
const kept = (page: Page) =>
  page.evaluate(() => JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage)]))

test.describe('web: login', () => {
  test('password login goes on to the page that was asked for and leaves nothing to steal', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const { person } = await stack.newcomer('پرویز نمونه', ['member'])
    await page.goto('/profile/sessions')
    await expect(page).toHaveURL(/\/login\?next=/u)
    await withPassword(page, person.mobile, 'یک رمز اشتباه طولانی')
    await expect(page.getByRole('alert')).toContainText('درست نیست')
    await expect(field(page, 'شمارهٔ موبایل یا ایمیل')).toHaveValue(person.mobile)
    await withPassword(page, person.mobile, person.password)
    await expect(page).toHaveURL(/\/profile\/sessions$/u)
    await expect(page.getByText('همین دستگاه')).toBeVisible()

    // INV-SEC-05: نشست در کوکی HttpOnly است و از جاوااسکریپت خوانده نمی‌شود
    const cookies = await context.cookies()
    expect(cookies.find(({ name }) => name === '__Host-hk_session')).toMatchObject({
      httpOnly: true,
      secure: true,
      sameSite: 'Lax',
      path: '/',
    })
    expect(await page.evaluate(() => document.cookie)).not.toContain('hk_session')
    const stored = await kept(page)
    for (const secret of [person.mobile, person.password, person.name, ...cookies.map(({ value }) => value)]) {
      expect(stored).not.toContain(secret)
    }
  })

  test('after login only a page of this app opens, whatever the link says', async ({ page, problems, stack }) => {
    void problems
    const { person } = await stack.newcomer('مینا نمونه', ['member'])
    for (const next of ['//elsewhere.test/x', 'https://elsewhere.test/', '/\\elsewhere.test', '/.//elsewhere.test']) {
      await page.goto(`/login?next=${encodeURIComponent(next)}`)
      await withPassword(page, person.mobile, person.password)
      await expect(menu(page)).toBeVisible()
      expect(page.url()).toBe(stack.url('main'))
      await page.context().clearCookies()
    }
  })

  test('login with a code from SMS, typed in Persian digits', async ({ page, problems, stack }) => {
    void problems
    const { person } = await stack.newcomer('سیما نمونه', ['member'])
    await page.goto('/login')
    await page.getByRole('radio', { name: 'با کد پیامکی' }).click()
    const seen = stack.reception.phones.smsCount(person.mobile)
    await field(page, 'شمارهٔ موبایل').fill(person.mobile.replace(/\d/gu, (d) => '۰۱۲۳۴۵۶۷۸۹'[Number(d)] ?? d))
    await button(page, 'فرستادن کد').click()
    const code = (await stack.reception.phones.sms(person.mobile, seen)).params?.['code'] ?? ''
    await expect(button(page, /فرستادن دوباره تا/u)).toBeDisabled()
    await field(page, 'کد پیامک‌شده').fill(code.replace(/\d/gu, (d) => '٠١٢٣٤٥٦٧٨٩'[Number(d)] ?? d))
    await button(page, 'ورود').click()
    await expect(menu(page)).toBeVisible()
  })

  test('a powerful role is asked for its second factor; a recovery code works once', async ({
    page,
    problems,
    stack,
  }) => {
    void problems
    const { person } = await stack.newcomer('کامران نمونه', ['admin'], 'factor')
    await page.goto('/login')
    await withPassword(page, person.mobile, person.password)
    await button(page, 'کد بازیابی').click()
    const code = person.recoveryCodes?.[0] ?? ''
    await field(page, 'کد بازیابی').fill(code)
    await button(page, 'تأیید').click()
    await expect(menu(page)).toBeVisible()

    await page.context().clearCookies()
    await page.goto('/login')
    await withPassword(page, person.mobile, person.password)
    await button(page, 'کد بازیابی').click()
    await field(page, 'کد بازیابی').fill(code)
    await button(page, 'تأیید').click()
    await expect(page.getByRole('alert')).toBeVisible()
    await expect(menu(page)).toBeHidden()
  })

  test('login with a password and the code of the authenticator app, which works once', async ({
    page,
    problems,
    stack,
  }) => {
    void problems
    const { person } = await stack.newcomer('کاوه نمونه', ['admin'], 'factor')
    const code = totpCode(person.totpSecret ?? '', totpStep() + 1) // سرور یک گام جلوتر را هم می‌پذیرد
    for (const [typed, enters] of [
      ['000000', false],
      [code.replace(/\d/gu, (d) => '۰۱۲۳۴۵۶۷۸۹'[Number(d)] ?? d), true],
      [code, false], // کسی که کد را از روی دست دیده باشد با آن وارد نمی‌شود
    ] as const) {
      await page.context().clearCookies()
      await page.goto('/login')
      await withPassword(page, person.mobile, person.password)
      await field(page, 'کد برنامهٔ رمزساز').fill(typed)
      await button(page, 'تأیید').click()
      await expect(enters ? menu(page) : page.getByRole('alert')).toBeVisible()
      await expect(menu(page)).toHaveCount(enters ? 1 : 0)
    }
  })

  test('forgotten password: code, new password, every other device is out', async ({
    page,
    browser,
    problems,
    stack,
  }) => {
    void problems
    const { person, session } = await stack.newcomer('هما نمونه', ['member'])
    const other = await browser.newContext({ baseURL: stack.url('main'), locale: 'fa-IR' })
    await enter(other, session)
    const second = await other.newPage()
    await second.goto('/')
    await expect(menu(second)).toBeVisible()

    await page.goto('/login')
    await page.getByRole('link', { name: 'رمز را فراموش کرده‌ام' }).click()
    const seen = stack.reception.phones.smsCount(person.mobile)
    await field(page, 'شمارهٔ موبایل').fill(person.mobile)
    await button(page, 'فرستادن کد').click()
    await field(page, 'کد پیامک‌شده').fill(
      (await stack.reception.phones.sms(person.mobile, seen)).params?.['code'] ?? '',
    )
    const fresh = 'باران نرم روی بام خانه'
    await field(page, 'رمز تازه').fill(fresh)
    await field(page, 'تکرار رمز تازه').fill(fresh)
    await button(page, 'ذخیرهٔ رمز').click()
    await page.getByRole('link', { name: 'رفتن به صفحهٔ ورود' }).click()
    await withPassword(page, person.mobile, fresh)
    await expect(menu(page)).toBeVisible()

    await second.goto('/')
    await expect(second).toHaveURL(/\/login/u)
    await other.close()
  })

  test('sign out ends every tab, and going back shows nothing', async ({ page, context, problems, stack }) => {
    void problems
    const { session } = await stack.newcomer('آرش نمونه', ['member'])
    await enter(context, session)
    await page.goto('/profile')
    const other = await context.newPage()
    await other.goto('/profile/sessions')
    await expect(other.getByText('همین دستگاه')).toBeVisible()
    await button(page, 'خروج').click()
    await expect(page).toHaveURL(/\/login$/u)
    await expect(other).toHaveURL(/\/login/u)
    await page.goBack()
    await expect(page).toHaveURL(/\/login/u)
    await expect(menu(page)).toBeHidden()
  })
})

test.describe('web: company', () => {
  test('two tabs work with two companies, and nothing of one is ever shown in the other', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const stamp = String(Date.now())
    const [first, second] = [`کارگاه ${stamp}`, `انبار ${stamp}`]
    const id = await stack.company(first)
    await stack.company(second)
    await stack.account(id, '1199', `صندوق ${stamp}`)

    await enter(context, stack.session('owner'))
    const other = await context.newPage()
    const search = (tab: Page) => tab.getByRole('searchbox')
    const account = (tab: Page) => button(tab, `۱۱۹۹ صندوق ${stamp}`)
    for (const [tab, name] of [
      [page, first],
      [other, second],
    ] as const) {
      await tab.goto('/settings/accounting/chart')
      await tab.getByTestId('company-switcher').selectOption({ label: name })
      await search(tab).fill('صندوق')
    }
    await expect(account(page)).toBeVisible()
    await expect(button(other, /صندوق/u).first()).toBeVisible()
    await expect(account(other)).toBeHidden()
    // هر برگه با بارگذاری دوباره هم شرکت خودش را دارد
    for (const [tab, name] of [
      [page, first],
      [other, second],
    ] as const) {
      await tab.reload()
      await expect(tab.getByTestId('company-switcher').locator('option:checked')).toHaveText(name)
    }

    // پاسخ دیررس شرکت پیشین روی صفحهٔ شرکت تازه نمی‌نشیند
    let release = (): void => undefined
    const held = new Promise<void>((resolve) => (release = resolve))
    await page.route(`**/api/v1/ledger/companies/${id}/**`, async (route) => {
      await held
      await route.continue().catch(() => undefined) // صفحه این درخواست را رها کرده است
    })
    await page.reload()
    await page.getByTestId('company-switcher').selectOption({ label: second })
    await search(page).fill('صندوق')
    await expect(button(page, /صندوق/u).first()).toBeVisible()
    release()
    await page.waitForTimeout(500)
    await expect(button(page, /صندوق/u).first()).toBeVisible()
    await expect(account(page)).toBeHidden()
  })

  test('a member without permission sees the reason, not the page, also by typing the address', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    await enter(context, stack.session('seller'))
    await page.goto('/')
    await expect(menu(page).getByRole('link')).toHaveText([/پیشخوان/u, /تنظیمات عمومی/u])
    await page.goto('/settings/members')
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('دسترسی ندارید')
    // خود API هم همین را می‌گوید؛ پنهان کردن دکمه تنها سد نیست
    const status = await page.evaluate(() => fetch('/api/v1/core/members').then((answer) => answer.status))
    expect(status).toBe(403)
  })
})

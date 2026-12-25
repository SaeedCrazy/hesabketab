import type { Page } from '@playwright/test'
import type { Session } from '../../stack/client.ts'
import { totpCode } from '../../stack/totp.ts'
import { newPerson } from '../../stack/people.ts'
import { button, enter, expect, field, menu, newCompanyForm, sent, test } from '../../fixtures/web.ts'

/** نشست درست پیش از رسیدن درخواست بعدی همین مسیر تمام می‌شود */
async function endBefore(page: Page, session: Session, path: string): Promise<void> {
  await page.route(
    path,
    async (route) => {
      await session.ok('POST', '/auth/logout')
      await route.continue()
    },
    { times: 1 },
  )
}

const dialog = (page: Page) => page.getByRole('dialog')

/** ورود دوباره در پنجره‌ای که روی صفحه باز می‌شود */
async function signInAgain(page: Page, person: { mobile: string; password: string; recoveryCodes?: string[] }) {
  const window = page.getByRole('dialog', { name: 'دوباره وارد شوید' })
  await expect(window).toBeVisible()
  await field(window, 'شمارهٔ موبایل یا ایمیل').fill(person.mobile)
  await field(window, 'رمز عبور').fill(person.password)
  await button(window, 'ورود').click()
  await button(window, 'کد بازیابی').click()
  await field(window, 'کد بازیابی').fill(person.recoveryCodes?.shift() ?? '')
  await button(window, 'تأیید').click()
}

test.describe('web: how people come in', () => {
  test('invitation: the token stays in the fragment, the number is proved, the name is asked', async ({
    page,
    problems,
    stack,
  }) => {
    void problems
    const urls: string[] = []
    page.on('request', (request) => urls.push(request.url(), request.headers()['referer'] ?? ''))
    const person = newPerson('شیرین نمونه')
    const link = new URL(await stack.invite(person, ['member']))
    const token = link.hash.slice(1)
    expect(token.length).toBeGreaterThan(20)
    await page.goto(link.pathname + link.hash)
    const seen = stack.reception.phones.smsCount(person.mobile)
    await button(page, 'فرستادن کد').click()
    const { params } = await stack.reception.phones.sms(person.mobile, seen)
    await field(page, 'کد پیامک‌شده').fill(params?.['code'] ?? '')
    await button(page, 'بررسی کد').click()

    const name = field(page, 'نام شما')
    await expect(name).toHaveValue(person.name) // نامی که دعوت‌کننده نوشته است و خود شخص درستش می‌کند
    await name.clear()
    await button(page, 'پذیرفتن دعوت').click()
    await expect(name).toHaveAttribute('aria-invalid', 'true')
    await name.fill('شیرین خانم نمونه')
    await button(page, 'پذیرفتن دعوت').click()
    await expect(menu(page)).toBeVisible()
    await expect(page.getByText('سلام شیرین خانم نمونه')).toBeVisible()
    expect(page.url()).toBe(stack.url('main'))
    expect(urls.filter((url) => url.includes(token))).toEqual([])
    expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).not.toContain(token)

    // همان پیوند بار دوم کار نمی‌کند و چیزی از کسب‌وکار نمی‌گوید
    await page.goto(link.pathname + link.hash)
    await button(page, 'پذیرفتن دعوت').click()
    await expect(page.getByRole('alert')).toBeVisible()
    await expect(page.getByText(stack.state.tenants.main.name)).toHaveCount(0)
  })

  test('handoff to another business shows the account and waits for a click, in every tab', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const { people, tenants } = stack.state
    await enter(context, stack.session('owner'))
    await page.goto('/businesses')
    await button(page, `باز کردن ${tenants.second.name}`).click()
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('با این حساب ادامه می‌دهید؟')
    expect(page.url()).toBe(stack.url('second', '/handoff')) // توکن در نشانی نمانده است
    await expect(page.getByRole('main')).toContainText(people.owner.name)
    await expect(page.getByRole('main')).toContainText(tenants.second.name)

    const other = await context.newPage()
    await other.goto(stack.url('second', '/settings/members'))
    await expect(button(other, 'بله، ادامه می‌دهم')).toBeVisible()
    await expect(menu(other)).toBeHidden()
    await other.close()

    await button(page, 'بله، ادامه می‌دهم').click()
    await expect(menu(page)).toBeVisible()
    await expect(page.getByRole('banner').getByText(tenants.second.name)).toBeVisible()
    await page.goto(stack.url('main', '/profile'))
    await expect(page.getByRole('banner').getByText(tenants.main.name)).toBeVisible()
  })

  test('a handoff that nobody confirmed does not keep the login page away later', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const { tenants } = stack.state
    const { person, session } = await stack.newcomer('پیمان نمونه', ['member'])
    await enter(context, session)
    // نشانهٔ تأیید نشده، از دیروز، و نشستی که دیگر نیست
    await page.goto('/profile')
    await page.evaluate(() => {
      localStorage.setItem('hk.handoff.unconfirmed', String(Date.now() - 86_400_000))
    })
    await session.ok('POST', '/auth/logout')
    await page.goto('/settings/general')
    await expect(page).toHaveURL(/\/login\?next=/u)
    await field(page, 'شمارهٔ موبایل یا ایمیل').fill(person.mobile)
    await field(page, 'رمز عبور').fill(person.password)
    await button(page, 'ورود').click()
    await expect(page).toHaveURL(/\/settings\/general$/u)
    await expect(page.getByRole('banner').getByText(tenants.main.name)).toBeVisible()
  })

  test('an invited person whose account has a second factor proves it before joining', async ({ browser, stack }) => {
    const { person, session } = await stack.newcomer('فرهاد نمونه', ['admin'], 'factor')
    await session.ok('POST', '/auth/logout')
    // همان شخص به کسب‌وکار دیگر همین مالک هم دعوت می‌شود
    const owner = await stack.elsewhere('owner', 'second')
    const roles = await stack.reception.roleIds(owner, ['member'])
    const link = new URL(await stack.reception.invite(owner, person, roles))
    const guest = await browser.newContext({ baseURL: stack.url('second'), locale: 'fa-IR' })
    const page = await guest.newPage()
    await page.goto(link.pathname + link.hash)
    const seen = stack.reception.phones.smsCount(person.mobile)
    await button(page, 'فرستادن کد').click()
    const { params } = await stack.reception.phones.sms(person.mobile, seen)
    await field(page, 'کد پیامک‌شده').fill(params?.['code'] ?? '')
    await button(page, 'بررسی کد').click()

    await button(page, 'کد بازیابی').click() // پیامک به‌تنهایی کافی نیست
    await expect(button(page, 'پذیرفتن دعوت')).toHaveCount(0)
    await field(page, 'کد بازیابی').fill(person.recoveryCodes?.shift() ?? '')
    await button(page, 'تأیید').click()
    await expect(page.getByText(person.name)).toBeVisible() // با حساب خودش می‌پیوندد و نام تازه‌ای نمی‌پرسند
    await button(page, 'پذیرفتن دعوت').click()
    await expect(menu(page)).toBeVisible()
    await expect(page.getByText(stack.state.tenants.second.name).first()).toBeVisible()
    await guest.close()
  })

  test('a powerful role sets up an authenticator before the first business page', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const { session } = await stack.newcomer('رامین نمونه', ['accountant', 'member'], 'sms')
    await enter(context, session)
    await page.goto('/settings/accounting/chart')
    await expect(page).toHaveURL(/\/second-factor\?next=/u)
    await button(page, 'شروع').click()
    await expect(page.getByRole('img', { name: 'کد QR برای برنامهٔ رمزساز' })).toBeVisible()
    const secret = (await page.locator('code').innerText()).trim()
    await field(page, 'کد برنامهٔ رمزساز').fill(totpCode(secret))
    await button(page, 'تأیید و روشن کردن').click()
    await expect(page.getByText('کدهای بازیابی را نگه دارید')).toBeVisible()
    await expect(page.getByText(secret)).toBeHidden()
    await page.getByRole('checkbox', { name: 'کدها را جای امنی نگه داشتم' }).check()
    await button(page, 'ادامه').click()
    await expect(page).toHaveURL(/\/settings\/accounting\/chart$/u)
    await expect(button(page, '۱ دارایی‌های جاری')).toBeVisible()
  })

  test('who has a password but no authenticator proves the password', async ({ page, context, problems, stack }) => {
    void problems
    const { session, person } = await stack.newcomer('یاسمن نمونه', ['accountant', 'member'])
    await enter(context, session)
    await page.goto('/settings/accounting/fiscal-years')
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('تأیید ورود')
    await field(page, 'رمز عبور').fill(person.password)
    await button(page, 'تأیید').click()
    await expect(page).toHaveURL(/\/settings\/accounting\/fiscal-years$/u)
  })
})

test.describe('web: the session ends while someone is typing', () => {
  test('the form stays, the same person signs in, and the work is done once', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const { session, person } = await stack.newcomer('مریم نمونه', ['admin'], 'factor')
    await enter(context, session)
    await page.goto('/settings/companies')
    const name = `شرکت نشست ${String(Date.now())}`
    await newCompanyForm(page, name)
    await endBefore(page, session, '**/api/v1/core/companies')

    const requests = sent(page, 'POST', /\/core\/companies$/u)
    await button(page, 'ذخیره').click()
    await signInAgain(page, person)
    await expect(page.getByRole('heading', { name })).toHaveCount(1)
    await expect(dialog(page)).toBeHidden()
    expect(new Set(requests.map(({ key }) => key)).size).toBe(1)
    expect(requests.map(({ body }) => body['name'])).toEqual(requests.map(() => name))
  })

  test('someone comes back to the tab after a while: the page asks again and keeps what was written', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const { session, person } = await stack.newcomer('بابک نمونه', ['admin'], 'factor')
    await enter(context, session)
    await page.goto('/settings/companies')
    await newCompanyForm(page, 'نیمه‌کاره')
    await session.ok('POST', '/auth/logout')
    await page.evaluate(() => {
      const now = Date.now
      Date.now = () => now() + 61_000
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await signInAgain(page, person)
    await expect(page.getByRole('dialog', { name: 'دوباره وارد شوید' })).toBeHidden()
    await expect(field(page, 'نام شرکت')).toHaveValue('نیمه‌کاره')
  })

  test('someone else signs in there: nothing of the first person is left on the page', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const { session } = await stack.newcomer('کامران نمونه', ['admin'], 'factor')
    const second = await stack.newcomer('لیلا نمونه', ['admin'], 'factor')
    await enter(context, session)
    await page.goto('/settings/companies')
    await newCompanyForm(page, 'نوشتهٔ نفر نخست')
    const requests = sent(page, 'POST', /\/core\/companies$/u)
    await endBefore(page, session, '**/api/v1/core/companies')
    await button(page, 'ذخیره').click()
    await signInAgain(page, second.person)
    await expect(page.getByText('لیلا نمونه').first()).toBeVisible()
    await expect(dialog(page)).toBeHidden()
    await expect(page.getByText('کامران نمونه')).toHaveCount(0)
    expect(requests).toHaveLength(1) // فقط همان که با ۴۰۱ برگشت
    const names = await stack.session('owner').ok('GET', '/core/companies?limit=200')
    expect(JSON.stringify(names)).not.toContain('نوشتهٔ نفر نخست')
  })

  test('a critical action after 15 minutes asks for the second factor and is then done once', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const { person, session: first } = await stack.newcomer('هومن نمونه', ['admin'], 'factor')
    await enter(context, await stack.stale(person, first))
    await page.goto('/settings/members')
    await button(page, 'دعوت عضو تازه').click()
    const guest = newPerson('تینا نمونه')
    await field(page, 'نام').fill(guest.name)
    await field(page, 'شمارهٔ موبایل').fill(guest.mobile)
    await page.getByRole('checkbox', { name: 'عضو ساده', exact: true }).check()
    const requests = sent(page, 'POST', /\/core\/members\/invitations$/u)
    const confirm = page.getByRole('dialog', { name: 'تأیید کنید که خودتان هستید' })

    await button(page, 'فرستادن دعوت').click()
    await expect(confirm).toBeVisible()
    await page.keyboard.press('Escape') // پشیمان شد: کاری انجام نشده و فرم هنوز هست
    await expect(confirm).toBeHidden()
    await expect(field(page, 'نام')).toHaveValue(guest.name)
    expect(stack.reception.phones.smsCount(guest.mobile)).toBe(0)

    await button(page, 'فرستادن دعوت').click()
    await button(confirm, 'کد بازیابی').click()
    await field(confirm, 'کد بازیابی').fill(person.recoveryCodes?.shift() ?? '')
    await button(confirm, 'تأیید').click()
    await expect(page.getByText(`دعوت برای ${guest.name} فرستاده شد.`)).toBeVisible()
    expect(stack.reception.phones.smsCount(guest.mobile)).toBe(1)
    expect(requests).toHaveLength(3)
    expect(requests[2]?.key).toBe(requests[1]?.key)
  })
})

import { expectNoHorizontalOverflow } from '../../fixtures/hk.ts'
import { PAGES } from '../../fixtures/pages.ts'
import { button, enter, expect, field, menu, newCode, test } from '../../fixtures/web.ts'

test.describe('web: accessibility (INV-FE-07)', () => {
  for (const scheme of ['light', 'dark'] as const) {
    test(`no serious axe finding on any page, ${scheme}`, async ({ page, context, problems, stack, axe }) => {
      void problems
      test.setTimeout(180_000) // axe روی بیست صفحه
      await page.emulateMedia({ colorScheme: scheme })
      for (const path of ['/login', '/forgot-password', '/no/such/page']) {
        await page.goto(path)
        await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
        await axe(page, `${path} (${scheme})`)
      }
      await enter(context, stack.session('owner'))
      for (const { path, ready } of PAGES) {
        await page.goto(path)
        await expect(ready(page)).toBeVisible()
        await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1)
        await axe(page, `${path} (${scheme})`)
      }
    })
  }

  test('dialogs, menus and long lists have no serious axe finding', async ({ page, context, problems, stack, axe }) => {
    void problems
    test.setTimeout(180_000)
    await enter(context, stack.session('owner'))
    const dialogs: [string, string][] = [
      ['/settings/members', 'دعوت عضو تازه'],
      ['/settings/roles', 'ساخت نقش تازه'],
      ['/settings/companies', 'ساخت شرکت'],
      ['/settings/approvals', 'ساخت قاعدهٔ تأیید'],
      ['/settings/accounting/chart', 'گروه تازه'],
      ['/settings/accounting/dimensions', 'نوع تازه'],
      ['/settings/accounting/fiscal-years', 'ساخت سال مالی'],
      ['/settings/accounting/mapping', 'تغییر'],
    ]
    for (const [path, opener] of dialogs) {
      await page.goto(path)
      await button(page, opener).first().click()
      await expect(page.getByRole('dialog')).toBeVisible()
      await axe(page, `${path}: ${opener}`)
    }
    await page.goto('/settings/roles')
    await page.getByRole('link', { name: 'مدیر', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'اجازه‌ها' })).toBeVisible()
    await axe(page, 'role with all permissions')
    await page.goto('/settings/members')
    await page.getByRole('link', { name: stack.state.people.manager.name }).click()
    await expect(page.getByRole('heading', { name: 'همهٔ کارهایی که می‌تواند بکند' })).toBeVisible()
    await axe(page, 'member')
    await page.setViewportSize({ width: 390, height: 800 })
    await page.goto('/')
    await button(page, 'باز کردن منو').click()
    await expect(menu(page)).toBeVisible()
    await axe(page, 'phone menu')
  })

  test('only the keyboard: sign in, reach the page, create a company, focus never gets lost', async ({
    page,
    problems,
    stack,
  }) => {
    void problems
    const { person } = await stack.newcomer('فرزانه نمونه', ['admin'], 'factor')
    const focused = () => page.locator(':focus')
    const reach = async (name: string | RegExp, role: 'button' | 'link' | 'textbox' | 'combobox') => {
      const target = page.getByRole(role, { name, exact: typeof name === 'string' }).first()
      // پس از آخرین ایستگاه، Tab از صفحه بیرون می‌رود و دور بعد از سر صفحه است؛ جای دیگری نباید گم شود
      let last = false
      for (let i = 0; i < 80; i++) {
        if (await target.evaluate((el) => el === document.activeElement)) return
        await page.keyboard.press('Tab')
        const place = await page.evaluate(() => {
          const stops = [
            ...document.querySelectorAll<HTMLElement>('a[href], button, input, select, textarea, [tabindex]'),
          ]
          const usable = stops.filter((el) => el.tabIndex >= 0 && !el.matches(':disabled') && el.checkVisibility())
          return { lost: document.activeElement === document.body, last: document.activeElement === usable.at(-1) }
        })
        expect(place.lost && !last, 'focus is nowhere in the middle of the page').toBe(false)
        last = place.last
      }
      throw new Error(`Tab never reaches ${String(name)}`)
    }
    await page.goto('/login?next=/settings/companies')
    await expect(button(page, 'ورود')).toBeVisible()
    await reach('شمارهٔ موبایل یا ایمیل', 'textbox')
    await page.keyboard.type(person.mobile)
    await reach('رمز عبور', 'textbox')
    await page.keyboard.type(person.password)
    await page.keyboard.press('Enter')
    await expect(button(page, 'کد بازیابی')).toBeVisible()
    await reach('کد بازیابی', 'button')
    await page.keyboard.press('Enter')
    await reach('کد بازیابی', 'textbox')
    await page.keyboard.type(person.recoveryCodes?.[0] ?? '')
    await page.keyboard.press('Enter')

    await expect(button(page, 'ساخت شرکت')).toBeVisible()
    // پرش به محتوا: نخستین ایستگاه صفحه است و از روی منو می‌گذرد
    await page.reload()
    await expect(button(page, 'ساخت شرکت')).toBeVisible()
    await page.keyboard.press('Tab')
    await expect(focused()).toHaveText('پرش به محتوای اصلی')
    await page.keyboard.press('Enter')
    await page.keyboard.press('Tab')
    expect(await focused().evaluate((el) => el.closest('main') !== null)).toBe(true)

    await reach('ساخت شرکت', 'button')
    await page.keyboard.press('Enter')
    const dialog = page.getByRole('dialog', { name: 'ساخت شرکت' })
    await expect(dialog).toHaveAttribute('aria-modal', 'true')
    await expect(field(page, 'نام شرکت')).toBeFocused()
    for (let i = 0; i < 25; i++) {
      await page.keyboard.press('Tab')
      expect(await dialog.evaluate((el) => el.contains(document.activeElement))).toBe(true)
    }
    await page.keyboard.press('Escape')
    await expect(dialog).toBeHidden()
    await expect(button(page, 'ساخت شرکت')).toBeFocused()

    await page.keyboard.press('Enter')
    const name = `شرکت صفحه‌کلید ${String(Date.now())}`
    await page.keyboard.type(name)
    await page.keyboard.press('Tab')
    await expect(field(page, 'کد کوتاه')).toBeFocused()
    await page.keyboard.type(newCode()) // رسیدن با Tab متن پیشنهادی را انتخاب می‌کند
    await page.keyboard.press('Enter')
    await expect(dialog).toBeHidden()
    await expect(page.getByRole('heading', { name })).toBeVisible()
    // صفحه‌خوان هم خبر ذخیره را می‌شنود
    await expect(page.locator('[aria-live="polite"]').filter({ hasText: 'ذخیره شد' })).toBeVisible()
  })

  test('Escape in any window gives the focus back to the button that opened it', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    test.setTimeout(90_000)
    await enter(context, stack.session('owner'))
    const windows = page.getByRole('dialog')
    for (const [path, openers] of Object.entries({
      '/settings/companies': ['ساخت شرکت', 'ویرایش مشخصات', 'افزودن شعبه', 'غیرفعال کردن'],
      '/settings/members': ['دعوت عضو تازه'],
      '/settings/roles': ['ساخت نقش تازه'],
      '/settings/approvals': ['ساخت قاعدهٔ تأیید'],
      '/settings/accounting/chart': ['گروه تازه', 'حساب‌های ویژهٔ صنف', '۱ دارایی‌های جاری'],
      '/settings/accounting/dimensions': ['نوع تازه', 'ویرایش این نوع', 'افزودن مرکز هزینه'],
      '/settings/accounting/fiscal-years': ['ساخت سال مالی'],
      '/settings/accounting/mapping': ['تغییر'],
      '/profile/security': ['کدهای بازیابی تازه', 'خاموش کردن رمزساز'],
      '/profile/sessions': ['خروج از همهٔ دستگاه‌ها'],
    })) {
      await page.goto(path)
      for (const name of openers) {
        const opener = button(page, name).first()
        await expect(opener).toBeEnabled()
        await opener.focus()
        await page.keyboard.press('Enter')
        await expect(windows, `${path} ${name}`).toHaveCount(1)
        await expect
          .poll(() => windows.evaluate((el) => el.contains(document.activeElement)), `${path} ${name}: focus is inside`)
          .toBe(true)
        await page.keyboard.press('Escape')
        await expect(windows, `${path} ${name}`).toHaveCount(0)
        await expect(opener, `${path} ${name}`).toBeFocused()
      }
    }
  })

  for (const width of [390, 1280]) {
    test(`text at 200 % still fits at ${String(width)} px`, async ({ page, context, problems, stack }) => {
      void problems
      test.setTimeout(120_000)
      await enter(context, stack.session('owner'))
      await page.setViewportSize({ width, height: 800 })
      await page.addInitScript(() => {
        document.addEventListener('DOMContentLoaded', () => (document.documentElement.style.fontSize = '200%'))
      })
      for (const { path, ready } of PAGES) {
        await page.goto(path)
        await expect(ready(page)).toBeVisible()
        await expectNoHorizontalOverflow(page)
      }
    })
  }
})

import type { Locator } from '@playwright/test'
import { button, enter, expect, field, newCode, sent, test } from '../../fixtures/web.ts'

/** نوشتن در فیلد و رفتن از آن، همان لحظه‌ای که مقدار پذیرفته یا رد می‌شود */
async function write(target: Locator, text: string): Promise<void> {
  await target.fill(text)
  await target.blur()
}

test.describe('web: Jalali dates', () => {
  test('INV-TXT-01: every digit and separator people use gives the same day in ISO', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    await enter(context, stack.session('owner'))
    await page.goto('/settings/companies')
    await button(page, 'ساخت شرکت').click()
    const start = field(page, 'روز شروع')
    // پیشنهاد: سال شمسی جاری
    await expect(start).toHaveValue(/^[۰-۹]{4}\/۰۱\/۰۱$/u)
    for (const text of ['۱۴۰۵/۰۱/۰۱', '1405-1-1', '١٤٠٥/١/١', '۱۴۰۵/۱/۱']) {
      await write(start, text)
      await expect(start, text).toHaveValue('۱۴۰۵/۰۱/۰۱')
      await expect(start).not.toHaveAttribute('aria-invalid', 'true')
    }
    // ۳۰ اسفند فقط در سال کبیسه هست
    const end = field(page, 'روز پایان')
    await write(end, '۱۴۰۵/۱۲/۳۰')
    await expect(end).toHaveAttribute('aria-invalid', 'true')
    await expect(page.getByText('تاریخ معتبر نیست')).toBeVisible()
    const requests = sent(page, 'POST', /\/core\/companies$/u)
    const name = `شرکت تاریخ ${String(Date.now())}`
    await field(page, 'نام شرکت').fill(name)
    await field(page, 'کد کوتاه').fill(newCode())
    await button(page, 'ذخیره').click()
    await expect(end).toHaveAttribute('aria-invalid', 'true')
    expect(requests).toEqual([])
    await write(end, '۱۴۰۵/۱۲/۲۹')
    await button(page, 'ذخیره').click()
    await expect(page.getByRole('dialog')).toBeHidden()
    expect(requests.map(({ body }) => body)).toEqual([
      expect.objectContaining({ name, first_fiscal_year: { start_date: '2026-03-21', end_date: '2027-03-20' } }),
    ])
  })

  test('the calendar works with the keyboard and Escape closes only the calendar', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    await enter(context, stack.session('owner'))
    await page.goto('/settings/companies')
    await button(page, 'ساخت شرکت').click()
    const start = field(page, 'روز شروع')
    await write(start, '۱۴۰۵/۰۱/۳۰')
    const opener = button(page, 'باز کردن تقویم').first()
    await opener.focus()
    await page.keyboard.press('Enter')
    const calendar = page.getByRole('dialog', { name: 'تقویم' })
    await expect(calendar).toBeVisible()
    await page.keyboard.press('ArrowLeft') // در راست‌به‌چپ، چپ روز بعد است
    await page.keyboard.press('ArrowLeft')
    await page.keyboard.press('Enter')
    await expect(start).toHaveValue('۱۴۰۵/۰۲/۰۱')
    await page.keyboard.press('Enter')
    await expect(calendar).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(calendar).toBeHidden()
    await expect(page.getByRole('dialog', { name: 'ساخت شرکت' })).toBeVisible()
  })
})

test.describe('web: the calendar in a window', () => {
  // کامپیوتر ضعیف (بی پویانمایی) و قوی (پنجره با پویانمایی باز می‌شود) هر کدام راه جدایی برای گم کردن جای تقویم دارند
  for (const { width, cores, fx } of [
    { width: 768, cores: 2, fx: 'lite' },
    { width: 768, cores: 16, fx: 'full' },
    { width: 1280, cores: 2, fx: 'lite' },
    { width: 1280, cores: 16, fx: 'full' },
  ]) {
    test(`every day can be clicked, both start and end, at ${String(width)} px with ${fx} effects`, async ({
      page,
      context,
      problems,
      stack,
    }) => {
      void problems
      test.setTimeout(60_000)
      await page.setViewportSize({ width, height: 800 })
      await page.addInitScript((count) => {
        Object.defineProperty(navigator, 'hardwareConcurrency', { value: count })
      }, cores)
      await enter(context, stack.session('owner'))
      for (const [path, opener] of [
        ['/settings/companies', 'ساخت شرکت'],
        ['/settings/accounting/fiscal-years', 'ساخت سال مالی'],
      ] as const) {
        await page.goto(path)
        await expect(page.locator('html')).toHaveAttribute('data-fx', fx)
        await expect(button(page, opener)).toBeEnabled()
        // دو کلیک تند: تقویم اول وقتی باز می‌شود که پنجره هنوز در حال آمدن است
        await button(page, opener).evaluate(async (one: HTMLElement) => {
          const frame = () => new Promise(requestAnimationFrame)
          one.click()
          const toggle = () => document.querySelector<HTMLElement>('[role=dialog] button[aria-controls$="-cal"]')
          while (toggle() === null) await frame()
          await frame()
          toggle()?.click()
        })
        for (const [index, name] of ['روز شروع', 'روز پایان'].entries()) {
          if (index > 0) await button(page, 'باز کردن تقویم').nth(index).click()
          const calendar = page.getByRole('dialog', { name: 'تقویم' })
          await expect(calendar).toBeVisible()
          // دکمه‌ای که زیر چیز دیگری یا بیرون صفحه باشد «دیده می‌شود» ولی کلیک به آن نمی‌رسد
          const covered = () =>
            calendar.getByRole('button').evaluateAll((all) =>
              all.flatMap((one) => {
                const { x, y, width: w, height: h } = one.getBoundingClientRect()
                const hit = document.elementFromPoint(x + w / 2, y + h / 2)
                return hit !== null && one.contains(hit) ? [] : [one.getAttribute('data-date') ?? one.ariaLabel]
              }),
            )
          await expect.poll(covered, `${path} ${name}`).toEqual([])
          const shared = async () => {
            const [own, input] = [await calendar.boundingBox(), await field(page, name).boundingBox()]
            if (own === null || input === null) return 0
            return Math.min(own.x + own.width, input.x + input.width) - Math.max(own.x, input.x)
          }
          await expect.poll(shared, `${path}: the calendar of ${name} stands at its own field`).toBeGreaterThan(150)
          await calendar.locator('[data-date]').nth(9).click()
          await expect(calendar).toBeHidden()
          await expect(field(page, name)).toHaveValue(/^[۰-۹]{4}\/[۰-۹]{2}\/۱۰$/u)
        }
      }
    })
  }
})

test.describe('web: amounts', () => {
  for (const [unit, label] of [
    ['IRR', 'ریال'],
    ['IRT', 'تومان'],
  ] as const) {
    test(`INV-FE-02: an amount typed key by key stays what was typed (${unit})`, async ({
      page,
      context,
      problems,
      stack,
    }) => {
      void problems
      await enter(context, stack.session('owner'))
      await page.goto('/profile')
      await page.getByRole('radio', { name: label }).click()
      await page.goto('/settings/approvals')
      await button(page, 'ساخت قاعدهٔ تأیید').first().click()
      const dialog = page.getByRole('dialog')
      await dialog.getByRole('combobox', { name: 'برای چه کاری؟' }).selectOption('ledger.journal')
      const name = `مبلغ تایپی ${unit} ${String(Date.now())}`
      await field(dialog, 'نام قاعده').fill(name)
      await dialog.getByRole('combobox', { name: 'مرحلهٔ ۱' }).selectOption({ label: 'هر کس با نقش مدیر' })
      const from = field(dialog, 'از چه مبلغی به بالا؟ (اختیاری)')
      for (const [typed, shown] of [
        ['12345', '۱۲٬۳۴۵'],
        ['12500000', '۱۲٬۵۰۰٬۰۰۰'],
        ['۱۲۵۰۰۰۰۰', '۱۲٬۵۰۰٬۰۰۰'],
        ['1,234,500', '۱٬۲۳۴٬۵۰۰'],
      ] as const) {
        await from.clear()
        await from.pressSequentially(typed)
        await expect(from, `while typing ${typed}`).toHaveValue(shown)
        await from.blur()
        await expect(from, `after ${typed}`).toHaveValue(shown)
      }
      // درست کردن یک رقم وسط عدد: مکان‌نما همان‌جا می‌ماند و رقم بعدی کنار همان می‌نشیند
      await from.press('End')
      for (let step = 0; step < 4; step++) await from.press('ArrowLeft') // پس از ۱٬۲۳۴
      await from.press('Backspace')
      await from.pressSequentially('78')
      await expect(from).toHaveValue('۱۲٬۳۷۸٬۵۰۰')
      const requests = sent(page, 'POST', /\/core\/approval-policies$/u)
      await button(dialog, 'ذخیره').click()
      await expect(dialog).toBeHidden()
      expect(requests[0]?.body).toMatchObject({ name, min_amount: unit === 'IRR' ? '12378500' : '123785000' })
      await expect(page.locator('.card').filter({ hasText: name })).toContainText('۱۲٬۳۷۸٬۵۰۰')
    })
  }

  test('INV-FE-02: toman is only how it is written; the request and the store hold rials', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    await context.grantPermissions(['clipboard-read', 'clipboard-write'])
    await enter(context, stack.session('owner'))
    await page.goto('/profile')
    await page.getByRole('radio', { name: 'تومان' }).click()
    await page.goto('/settings/approvals')
    await button(page, 'ساخت قاعدهٔ تأیید').first().click()
    const dialog = page.getByRole('dialog')
    await dialog.getByRole('combobox', { name: 'برای چه کاری؟' }).selectOption('ledger.journal')
    const name = `سندهای بزرگ ${String(Date.now())}`
    await field(dialog, 'نام قاعده').fill(name)
    await dialog.getByRole('combobox', { name: 'کجا؟' }).selectOption({ index: 1 })
    await dialog.getByRole('combobox', { name: 'مرحلهٔ ۱' }).selectOption({ label: 'هر کس با نقش مدیر' })
    const from = field(dialog, 'از چه مبلغی به بالا؟ (اختیاری)')

    // چسباندن از جای دیگر، با جداکنندهٔ فارسی یا رقم عربی
    for (const text of ['۱٬۲۳۴٬۵۰۰', '١٬٢٣٤٬٥٠٠', '1,234,500', '1234500']) {
      await from.fill('')
      await page.evaluate((copied) => navigator.clipboard.writeText(copied), text)
      await from.press('ControlOrMeta+V')
      await from.blur()
      await expect(from, text).toHaveValue('۱٬۲۳۴٬۵۰۰')
    }
    const requests = sent(page, 'POST', /\/core\/approval-policies$/u)
    await write(from, 'یک میلیون')
    await button(dialog, 'ذخیره').click()
    await expect(from).toHaveAttribute('aria-invalid', 'true')
    expect(requests).toEqual([]) // مبلغ ناخوانا «همهٔ سندها» معنی نمی‌شود
    await write(from, '۱٬۲۳۴٬۵۰۰')
    await button(dialog, 'ذخیره').click()
    await expect(dialog).toBeHidden()
    expect(requests[0]?.body).toMatchObject({ min_amount: '12345000', subject_type: 'ledger.journal' })

    const card = page
      .getByRole('region')
      .or(page.locator('section, article, div.card'))
      .filter({ hasText: name })
      .last()
    await expect(card).toContainText('۱٬۲۳۴٬۵۰۰')
    await expect(card).toContainText('تومان')
    // همان مبلغ با واحد دیگر؛ چیزی که نگه داشته شده عوض نمی‌شود
    await page.goto('/profile')
    await page.getByRole('radio', { name: 'ریال' }).click()
    await page.goto('/settings/approvals')
    await expect(card).toContainText('۱۲٬۳۴۵٬۰۰۰')
    await expect(card).toContainText('ریال')
  })
})

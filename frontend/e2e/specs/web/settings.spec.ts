import type { Page } from '@playwright/test'
import type { Json, Session } from '../../stack/client.ts'
import { button, choose, enter, expect, field, newCode, sent, test } from '../../fixtures/web.ts'

/** ردیف یک تنظیم با عنوان خودش */
const setting = (page: Page, title: string) =>
  page.locator('form').filter({ has: page.getByRole('heading', { level: 3, name: title, exact: true }) })
const where = (page: Page, label: string) =>
  page.getByRole('combobox', { name: 'این تنظیم‌ها برای کجاست؟' }).selectOption({ label })
const card = (page: Page, name: string) =>
  page.locator('.card').filter({ has: page.getByRole('heading', { name, exact: true }) })

const WINDOW = 'core.numbering.device_window'
/** مقدار مانده از اجرای نیمه‌کارهٔ پیش؛ این تنظیم مال همهٔ کسب‌وکار است */
async function forget(owner: Session): Promise<void> {
  const { data } = await owner.ok('GET', '/core/settings')
  const row = (data as Json[]).find(({ key }) => key === WINDOW)
  const [stored] = ((row?.['stored'] ?? []) as Json[]).filter(({ level }) => level === 'tenant')
  if (stored === undefined) return
  await owner.ok('DELETE', `/core/settings/${WINDOW}?level=tenant`, undefined, {
    'If-Match': `"${String(stored['row_version'])}"`,
  })
}

test.describe('web: what is saved in the settings is what comes back', () => {
  test('INV-SET-01: a company follows the business until it has its own value, and follows it again after the reset', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const owner = stack.session('owner')
    await forget(owner)
    const name = `تنظیم ${String(Date.now())}`
    await stack.company(name)
    await enter(context, owner)
    await page.goto('/settings/general')
    const row = setting(page, 'شماره‌های آماده برای هر صندوق')
    const value = field(row, 'شماره‌های آماده برای هر صندوق')
    const company = `شرکت ${name}`
    await choose(page, name)
    const requests = sent(page, 'PUT', /\/core\/settings\//u)

    await expect(value).toHaveValue('۱۰۰۰۰')
    await expect(row).toContainText('پیش‌فرض')
    await value.fill('۲۰۰۰۰')
    await button(row, 'ذخیره').click()
    await expect(row).toContainText('تنظیم کسب‌وکار')

    await where(page, company)
    await expect(value).toHaveValue('۲۰۰۰۰') // از کسب‌وکار ارث می‌برد
    await expect(button(row, 'برگشت به پیش‌فرض')).toHaveCount(0) // و خودش چیزی ندارد که برگردد
    await value.fill('500')
    await button(row, 'ذخیره').click()
    await expect(row).toContainText('تنظیم شرکت')
    await page.reload()
    await where(page, company)
    await expect(value).toHaveValue('۵۰۰')
    await where(page, 'شعبهٔ مرکزی (شعبه)')
    await expect(value).toHaveValue('۵۰۰') // شعبه از شرکت خودش ارث می‌برد
    await where(page, 'کل کسب‌وکار')
    await expect(value).toHaveValue('۲۰۰۰۰') // مقدار شرکت به کسب‌وکار نرسیده است

    await where(page, company)
    await button(row, 'برگشت به پیش‌فرض').click()
    await expect(value).toHaveValue('۲۰۰۰۰')
    await expect(row).toContainText('تنظیم کسب‌وکار')
    await where(page, 'کل کسب‌وکار')
    await button(row, 'برگشت به پیش‌فرض').click()
    await expect(value).toHaveValue('۱۰۰۰۰')
    await page.reload()
    await expect(value).toHaveValue('۱۰۰۰۰')
    expect(requests.map(({ body }) => [body['level'], body['value']])).toEqual([
      ['tenant', 20_000],
      ['company', 500],
    ])
  })

  test('a role: the permissions that are ticked are the ones its members get', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const owner = stack.session('owner')
    await enter(context, owner)
    await page.goto('/settings/roles')
    await button(page, 'ساخت نقش تازه').click()
    const name = `سرپرست شیفت ${String(Date.now())}`
    await field(page, 'نام نقش').fill(name)
    await page.getByRole('combobox', { name: 'شروع از' }).selectOption({ label: 'عضو ساده' })
    await button(page, 'ساخت نقش').click()
    const id = await page
      .waitForURL(/\/settings\/roles\/[0-9a-f-]{36}$/u)
      .then(() => new URL(page.url()).pathname.split('/').at(-1) ?? '')
    const permissions = async () => new Set((await owner.ok('GET', `/core/roles/${id}`))['permissions'] as string[])
    const before = await permissions()
    expect(before.has('core.member.read')).toBe(false)

    const search = page.getByRole('searchbox')
    const member = page.getByRole('checkbox', { name: 'دیدن اعضا', exact: true })
    const own = page.getByRole('checkbox', { name: 'تنظیمات شخصی خود', exact: true })
    await search.fill('دیدن اعضا')
    await member.check()
    await search.fill('تنظیمات شخصی')
    await own.uncheck()
    await button(page, 'ذخیرهٔ اجازه‌ها').click()
    await expect(page.getByText('ذخیره شد.')).toBeVisible()
    await expect(button(page, 'ذخیرهٔ اجازه‌ها')).toBeDisabled()
    await page.reload()
    await search.fill('دیدن اعضا')
    await expect(member).toBeChecked()
    await search.fill('تنظیمات شخصی')
    await expect(own).not.toBeChecked()
    const expected = new Set([...before, 'core.member.read'])
    expected.delete('core.setting.self')
    expect(await permissions()).toEqual(expected)
  })

  test('a branch: added, renamed and switched off', async ({ page, context, problems, stack }) => {
    void problems
    const owner = stack.session('owner')
    const name = `شرکت شعبه‌دار ${String(Date.now())}`
    const company = await stack.company(name)
    await enter(context, owner)
    await page.goto('/settings/companies')
    const box = card(page, name)
    const dialog = page.getByRole('dialog')
    await button(box, 'افزودن شعبه').click()
    await field(dialog, 'نام شعبه').fill('شعبهٔ بازار')
    const code = newCode()
    await field(dialog, 'کد کوتاه').fill(code)
    await button(dialog, 'ذخیره').click()
    await expect(dialog).toBeHidden()

    await button(box, 'ویرایش «شعبهٔ بازار»').click()
    await expect(field(dialog, 'نام شعبه')).toHaveValue('شعبهٔ بازار')
    await field(dialog, 'نام شعبه').fill('شعبهٔ بازار بزرگ')
    await button(dialog, 'ذخیره').click()
    await expect(dialog).toBeHidden()

    const branch = box.getByRole('listitem').filter({ hasText: 'شعبهٔ بازار بزرگ' })
    await button(branch, 'غیرفعال کردن «شعبهٔ بازار بزرگ»').click()
    await button(dialog, 'غیرفعال کردن شعبه').click()
    await expect(dialog).toBeHidden()
    await page.reload()
    await expect(branch).toContainText('غیرفعال')
    const { data } = await owner.ok('GET', `/core/branches?company_id=${company}`)
    const branches = (data as Json[]).map(({ name, code, is_active: active }) => [name, code, active])
    expect(branches.sort()).toEqual([
      ['شعبهٔ بازار بزرگ', code, false],
      ['شعبهٔ مرکزی', 'main', true], // سرور با هر شرکت می‌سازد
    ])
  })

  test('how the news reaches me is mine alone and stays', async ({ page, context, problems, stack }) => {
    void problems
    const { session } = await stack.newcomer('نگار نمونه', ['member'])
    const saved = async (who: Session) => {
      const { data } = await who.ok('GET', '/core/notification-preferences')
      return (data as Json[]).find(({ category, channel }) => category === 'core.approval' && channel === 'email')
    }
    const others = await saved(stack.session('seller'))
    await enter(context, session)
    await page.goto('/profile/notifications')
    const email = page.getByRole('checkbox', { name: 'درخواست تأیید: ایمیل' })
    await expect(email).not.toBeChecked()
    await expect(page.getByRole('checkbox', { name: 'امنیت حساب: در برنامه' })).toBeDisabled() // خبر امنیتی خاموش نمی‌شود
    await email.check()
    await button(page, 'ذخیره').click()
    await expect(page.getByText('ذخیره شد.')).toBeVisible()
    await page.reload()
    await expect(email).toBeChecked()
    await expect(button(page, 'ذخیره')).toBeDisabled()
    expect(await saved(session)).toMatchObject({ enabled: true })
    expect(await saved(stack.session('seller'))).toEqual(others)
  })

  test('INV-APR-03: only roles that can decide are offered, and a rule that nobody can answer says so', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const owner = stack.session('owner')
    const name = `قاعدهٔ بی‌پاسخ ${String(Date.now())}`
    const company = await stack.company(name)
    // سرور قاعدهٔ بی‌پاسخ را هنگام ساختن رد می‌کند، ولی نقش شاید بعد مجوزش را از دست بدهد؛ صفحه آن را نشان می‌دهد
    const role = { name: `بازبین ${name}`, permissions: ['core.approval.request.decide'] }
    const { id, row_version } = await owner.ok('POST', '/core/roles', role)
    const steps = [{ approver_kind: 'role', role_id: id, min_approvals: 1 }]
    const policy = { name, subject_type: 'ledger.fiscal_period', company_id: company, steps }
    await owner.ok('POST', '/core/approval-policies', policy)
    const version = { 'If-Match': `"${String(row_version)}"` }
    await owner.ok('PUT', `/core/roles/${String(id)}/permissions`, { permissions: [] }, version)

    await enter(context, owner)
    await page.goto('/settings/approvals')
    const rule = card(page, name)
    await expect(rule).toContainText('کسی نیست که تا آخر تأییدش کند')
    await button(rule, 'ویرایش').click()
    const dialog = page.getByRole('dialog')
    const step = dialog.getByRole('combobox', { name: 'مرحلهٔ ۱' })
    await expect(step.locator('option:checked')).toHaveText(`هر کس با نقش ${role.name}`)
    await expect(dialog).toContainText('این نقش اجازهٔ «تأیید یا رد درخواست‌ها» را ندارد')
    await expect(step.getByRole('option', { name: 'هر کس با نقش فروشنده' })).toHaveCount(0)
    const requests = sent(page, 'PATCH', /\/core\/approval-policies\//u)
    await field(dialog, 'نام قاعده').fill(`${name} تازه`)
    await button(dialog, 'ذخیره').click()
    await expect(step).toHaveAttribute('aria-invalid', 'true')
    expect(requests).toEqual([])
    await step.selectOption({ label: 'هر کس با نقش مدیر' })
    await button(dialog, 'ذخیره').click()
    await expect(dialog).toBeHidden()
    await expect(card(page, `${name} تازه`)).not.toContainText('کسی نیست که تا آخر تأییدش کند')
    await page.reload()
    await button(card(page, `${name} تازه`), 'ویرایش').click()
    await expect(step.locator('option:checked')).toHaveText('هر کس با نقش مدیر')
  })

  test('a refresh that fails behind the page keeps what someone is typing', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    await page.clock.install()
    await enter(context, stack.session('owner'))
    await page.goto('/settings/general')
    const title = 'شماره‌های آماده برای هر صندوق'
    const typing = field(setting(page, title), title)
    await typing.fill('12')
    // پس از مدتی به این برگه برمی‌گردد؛ خواندن دوباره به سرور نمی‌رسد
    let asked = 0
    await page.route(/\/api\/v1\/core\/settings/u, async (route) => {
      asked += 1
      await route.abort('connectionrefused')
    })
    await page.clock.fastForward('02:00')
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange', { bubbles: true })))
    await expect(page.getByText('آنچه می‌بینید شاید کمی قدیمی باشد')).toBeVisible({ timeout: 15_000 })
    expect(asked).toBeGreaterThan(0)
    await expect(typing).toBeFocused()
    await expect(typing).toHaveValue('12')
    await page.keyboard.type('5')
    await expect(typing).toHaveValue('125')

    await page.unroute(/\/api\/v1\/core\/settings/u)
    await button(page, 'تلاش دوباره').click()
    await expect(page.getByText('آنچه می‌بینید شاید کمی قدیمی باشد')).toBeHidden()
    await expect(typing).toHaveValue('125')
  })
})

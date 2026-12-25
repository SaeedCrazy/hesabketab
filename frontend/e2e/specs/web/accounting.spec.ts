import type { Page } from '@playwright/test'
import { text, type Json } from '../../stack/client.ts'
import { button, enter, expect, field, sent, test } from '../../fixtures/web.ts'

const choose = (page: Page, name: string) => page.getByTestId('company-switcher').selectOption({ label: name })
const period = (page: Page, name: string) => page.getByRole('row').filter({ hasText: name })

test.describe('web: accounting settings', () => {
  test('INV-LED-20: a locked period says before the lock who must approve, and opens only with a second person', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    test.setTimeout(60_000)
    const owner = stack.session('owner')
    const name = `قفل دوره ${String(Date.now())}`
    const companyId = await stack.company(name)
    await enter(context, owner)
    await page.goto('/settings/accounting/fiscal-years')
    await choose(page, name)
    await page.getByRole('row').nth(1).getByRole('link').click()

    // پیش از قفل کردن: هنوز کسی برای تأیید تعیین نشده است
    await expect(page.getByText('پیش از قفل کردن بخوانید')).toBeVisible()
    await page.getByRole('link', { name: 'ساختن قاعدهٔ تأیید' }).click()
    const form = page.getByRole('dialog')
    await expect(form.getByRole('combobox', { name: 'برای چه کاری؟' })).toHaveValue('ledger.fiscal_period')
    await form.getByRole('combobox', { name: 'کجا؟' }).selectOption({ label: name })
    await form.getByRole('combobox', { name: 'مرحلهٔ ۱' }).selectOption({ label: 'هر کس با نقش مدیر' })
    await button(form, 'ذخیره').click()
    await expect(form).toBeHidden()

    await page.goto('/settings/accounting/fiscal-years')
    await page.getByRole('row').nth(1).getByRole('link').click()
    await expect(page.getByText('قاعدهٔ تأیید آماده است')).toBeVisible()
    const first = period(page, 'فروردین')
    const dialog = page.getByRole('dialog')
    for (const step of ['بستن موقت', 'بستن']) {
      await button(first, step).click()
      await button(dialog, step).click()
      await expect(dialog).toBeHidden()
    }
    await button(first, 'قفل کردن').click()
    await button(dialog, 'قفل کردن').click()
    await expect(dialog.getByRole('alert')).toContainText('اول باید همهٔ سندهای این دوره قطعی شود.')
    // قطعی کردن سندها کار ناحیهٔ `closing` است؛ این‌جا فقط نتیجه‌اش گذاشته می‌شود، مثل `finalize` در آزمون‌های backend
    stack.sql(
      `BEGIN; SET LOCAL session_replication_role = replica;
       UPDATE ledger.fiscal_year SET finalized_through = start_date + 30 WHERE company_id = '${companyId}'; COMMIT;`,
    )
    await button(dialog, 'قفل کردن').click()
    await expect(dialog).toBeHidden()
    await expect(first).toContainText('قفل')

    // نفر اول می‌پرسد؛ خودش نمی‌تواند باز کند
    await button(first, 'باز کردن قفل').click()
    await button(page, 'فرستادن درخواست').click()
    await expect(page.getByText('دست‌کم پنج حرف بنویسید.')).toBeVisible()
    await field(page, 'دلیل').fill('یک سند فروردین جا مانده بود')
    await button(page, 'فرستادن درخواست').click()
    await expect(first).toContainText('در انتظار تأیید باز کردن')
    const [request] = (await owner.ok('GET', `/core/approval-requests?company_id=${companyId}`))['data'] as [Json]
    const path = `/core/approval-requests/${text(request, 'id')}/decisions`
    const own = await owner.call('POST', path, { decision: 'approve', step_no: 1 })
    expect(own.status).toBeGreaterThanOrEqual(400)

    // نفر دوم تأیید می‌کند و همان دوره با همان دلیل باز می‌شود
    await stack.session('manager').ok('POST', path, { decision: 'approve', step_no: 1 })
    await page.reload()
    await expect(first).toContainText('باز کردن تأیید شد')
    const requests = sent(page, 'POST', /\/fiscal-periods\/[^/]+\/status$/u)
    await button(first, 'باز کردن قفل').click()
    await expect(page.getByRole('dialog')).toContainText('یک سند فروردین جا مانده بود')
    await button(page.getByRole('dialog'), 'باز کردن قفل').click()
    await expect(page.getByRole('dialog')).toBeHidden()
    await expect(button(first, 'قفل کردن')).toBeVisible()
    await expect(button(first, 'باز کردن قفل')).toHaveCount(0)
    expect(requests.map(({ body }) => body)).toEqual([
      { to: 'closed', override_blockers: false, approval_request_id: text(request, 'id') },
    ])
  })

  test('chart: a new account is found by its Persian digits; a cost centre is added and found', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const stamp = String(Date.now()).slice(-6)
    const name = `کدینگ ${stamp}`
    await stack.company(name)
    await enter(context, stack.session('owner'))
    await page.goto('/settings/accounting/chart')
    await choose(page, name)
    const search = page.getByRole('searchbox')
    await search.fill('۱۱')
    await button(page, /^۱۱ /u).click()
    await button(page, 'افزودن زیرحساب').click()
    const dialog = page.getByRole('dialog', { name: 'حساب تازه' })
    await field(dialog, 'نام حساب').fill(`تنخواه ${stamp}`)
    await field(dialog, 'کد').fill('۱۱۷۷')
    await button(dialog, 'ذخیره').click()
    await expect(dialog).toBeHidden()
    await page.keyboard.press('Escape')
    for (const typed of ['۱۱۷۷', '1177', '١١٧٧', `تنخواه ${stamp}`]) {
      await search.fill(typed)
      await expect(button(page, `۱۱۷۷ تنخواه ${stamp}`), typed).toBeVisible()
    }

    await page.goto('/settings/accounting/dimensions')
    await page.getByRole('combobox', { name: 'نوع' }).selectOption({ label: 'مرکز هزینه' })
    await button(page, 'افزودن مرکز هزینه').click()
    const added = page.getByRole('dialog')
    await field(added, 'نام').fill(`فروشگاه مرکزی ${stamp}`)
    await field(added, 'کد').fill(stamp)
    await button(added, 'ذخیره').click()
    await expect(added).toBeHidden()
    await page.getByRole('searchbox').fill(`فروشگاه مركزي ${stamp}`) // با ی و ک عربی هم پیدا می‌شود (INV-TXT-01)
    await expect(page.getByRole('row').filter({ hasText: `فروشگاه مرکزی ${stamp}` })).toBeVisible()
  })
})

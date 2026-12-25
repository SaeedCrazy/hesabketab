import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import type { Page } from '@playwright/test'
import { text, type Session } from '../../stack/client.ts'
import type { Person } from '../../stack/people.ts'
import { button, enter, expect, field, sent, test } from '../../fixtures/web.ts'

const EXPORTS = /\/core\/exports$/u
const NAME = /^hesabketab-1[45]\d\d-[01]\d-[0-3]\d\.hkx$/u

/** پرونده‌ای که مرورگر می‌گیرد، همان است که سرور ساخته و امضا کرده است */
async function take(page: Page, session: Session): Promise<void> {
  const download = page.waitForEvent('download')
  await button(page, 'گرفتن پرونده').click()
  const file = await download
  expect(file.suggestedFilename()).toMatch(NAME)
  const bytes = await readFile(await file.path())
  const id = new URL(page.url()).searchParams.get('export') ?? ''
  const row = await session.ok('GET', `/core/exports/${id}`)
  expect(createHash('sha256').update(bytes).digest('hex')).toBe(text(row, 'sha256'))
}
async function confirm(page: Page, person: Person): Promise<void> {
  const window = page.getByRole('dialog', { name: 'تأیید کنید که خودتان هستید' })
  await button(window, 'کد بازیابی').click()
  await field(window, 'کد بازیابی').fill(person.recoveryCodes?.shift() ?? '')
  await button(window, 'تأیید').click()
  await expect(window).toBeHidden()
}

test.describe('web: taking the data out', () => {
  test('INV-AUTHZ-06: an old second factor is asked again, both to build the file and to take it', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    test.setTimeout(120_000) // خروجی را worker واقعی می‌سازد
    const code = `keeper_${String(Date.now())}`
    const permissions = ['core.export.create', 'core.export.download', 'core.setting.read']
    await stack.session('owner').ok('POST', '/core/roles', { name: 'نگه‌دارندهٔ داده‌ها', code, permissions })
    const { person, session } = await stack.newcomer('شهرام نمونه', ['member', code], 'factor')
    await enter(context, await stack.stale(person, session))
    await page.goto('/settings/export')
    const requests = sent(page, 'POST', EXPORTS)
    await button(page, 'ساختن خروجی').click()
    await confirm(page, person)
    await expect(page).toHaveURL(/\?export=[0-9a-f-]{36}$/u)
    expect(requests).toHaveLength(2) // یک بار رد شد و پس از تأیید همان درخواست با همان کلید انجام شد
    expect(requests[1]?.key).toBe(requests[0]?.key)
    await expect(button(page, 'گرفتن پرونده')).toBeVisible({ timeout: 60_000 }) // بی تازه کردن صفحه آماده می‌شود
    await expect(button(page, 'ساختن خروجی')).toBeEnabled()
    await take(page, session)

    // همان برگه پس از یک ربع: گرفتن پرونده هم خودش تأیید تازه می‌خواهد
    await enter(context, await stack.stale(person, session))
    await button(page, 'گرفتن پرونده').click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await page.keyboard.press('Escape') // پشیمان شد: پرونده‌ای نیامده و دکمه هنوز هست
    await expect(page.getByRole('dialog')).toBeHidden()
    const download = page.waitForEvent('download')
    await button(page, 'گرفتن پرونده').click()
    await confirm(page, person)
    expect((await download).suggestedFilename()).toMatch(NAME)

    // و صفحه‌ای که با همین نشانی دیرتر باز شود، پیش از گفتن وضعیت
    await enter(context, await stack.stale(person, session))
    await page.reload()
    await confirm(page, person)
    await expect(button(page, 'گرفتن پرونده')).toBeVisible()
  })

  test('a business that can only be read still gets its data out and sees its history', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    test.setTimeout(120_000)
    const session = stack.session('frozenOwner')
    await enter(context, session)
    await page.goto(stack.url('frozen', '/settings/export'))
    await expect(page.getByText('فقط می‌توانید ببینید.')).toBeVisible()
    await button(page, 'ساختن خروجی').click()
    await expect(button(page, 'گرفتن پرونده')).toBeVisible({ timeout: 60_000 })
    await take(page, session)

    await page.goto(stack.url('frozen', '/settings/accounting/fiscal-years'))
    await expect(button(page, 'ساخت سال مالی')).toBeDisabled()
    await page.getByRole('row').nth(1).getByRole('link').click()
    const first = page.getByRole('table').getByRole('row').nth(1)
    await expect(button(first, 'بستن موقت')).toBeDisabled()
    await button(first, 'تاریخچه').click()
    await expect(page.getByRole('dialog')).toContainText('وضعیت این دوره هنوز عوض نشده است.')
  })
})

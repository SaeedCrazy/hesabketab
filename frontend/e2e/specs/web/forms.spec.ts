import type { Page, Route } from '@playwright/test'
import type { Json } from '../../stack/client.ts'
import { button, enter, expect, field, newCompanyForm, passOn, sent, test } from '../../fixtures/web.ts'

const COMPANIES = /\/core\/companies$/u
const card = (page: Page, name: string) => page.getByRole('heading', { name, exact: true })

async function newCompany(page: Page, name: string): Promise<void> {
  await page.goto('/settings/companies')
  await newCompanyForm(page, name)
}

test.describe('web: every form survives real life', () => {
  test('INV-IDEM-01: double click sends one request', async ({ page, context, problems, stack }) => {
    void problems
    await enter(context, stack.session('owner'))
    const name = `دو کلیک ${String(Date.now())}`
    await newCompany(page, name)
    const requests = sent(page, 'POST', COMPANIES)
    await page.route('**/api/v1/core/companies', async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 400))
      await route.continue()
    })
    await button(page, 'ذخیره').dblclick()
    await page.keyboard.press('Enter')
    await expect(card(page, name)).toHaveCount(1)
    expect(requests).toHaveLength(1)
  })

  test('INV-IDEM-01: the answer is lost after the work is done; the next click does not do it again', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    await enter(context, stack.session('owner'))
    const name = `قطع ارتباط ${String(Date.now())}`
    await newCompany(page, name)
    const requests = sent(page, 'POST', COMPANIES)
    let lost = 0
    const offline = async (route: Route) => {
      if (route.request().method() !== 'POST') return route.continue()
      if (lost++ === 0) await passOn(route) // سرور شرکت را ساخت، ولی پاسخ به مرورگر نرسید
      return route.abort('connectionreset')
    }
    await page.route('**/api/v1/core/companies', offline)
    await button(page, 'ذخیره').click()
    await expect(page.getByRole('alert')).toContainText('ارتباط با سرور برقرار نشد')
    await expect(field(page, 'نام شرکت')).toHaveValue(name)
    const before = requests.length
    expect(before).toBeGreaterThan(1) // خود برنامه هم چند بار با همان کلید تلاش کرده است
    await page.unroute('**/api/v1/core/companies', offline)
    await button(page, 'ذخیره').click()
    await expect(page.getByRole('dialog')).toBeHidden()
    await expect(card(page, name)).toHaveCount(1)
    expect(requests).toHaveLength(before + 1)
    expect(new Set(requests.map(({ key }) => key)).size).toBe(1)
    const { data } = await stack.session('owner').ok('GET', '/core/companies?limit=200')
    expect((data as { name: string }[]).filter((one) => one.name === name)).toHaveLength(1)
    expect(problems.filter((line) => !line.includes('ERR_CONNECTION_RESET'))).toEqual([])
    problems.length = 0
  })

  test('a slow server: the button waits and the page says so', async ({ page, context, problems, stack }) => {
    void problems
    await enter(context, stack.session('owner'))
    const name = `سرور کند ${String(Date.now())}`
    await newCompany(page, name)
    await page.route('**/api/v1/core/companies', async (route) => {
      if (route.request().method() === 'POST') await new Promise((resolve) => setTimeout(resolve, 7500))
      await route.continue()
    })
    await button(page, 'ذخیره').click()
    await expect(page.getByRole('dialog').locator('button[type=submit]')).toHaveAttribute('aria-busy', 'true')
    await expect(page.getByText('کمی بیشتر از معمول طول کشیده است؛ صفحه را نبندید.')).toBeVisible({ timeout: 7400 })
    await expect(card(page, name)).toHaveCount(1)
  })

  test('412: someone else changed it; nothing is overwritten without being seen', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const stamp = String(Date.now())
    const id = await stack.company(`نسخهٔ یک ${stamp}`)
    const owner = stack.session('owner')
    await enter(context, owner)
    await page.goto('/settings/companies')
    const box = page.locator('.card').filter({ has: card(page, `نسخهٔ یک ${stamp}`) })
    await button(box, 'ویرایش مشخصات').click()
    await field(page, 'نام شرکت').fill(`نوشتهٔ من ${stamp}`)

    const { row_version: version } = await owner.ok('GET', `/core/companies/${id}`)
    const change = { name: `نوشتهٔ همکار ${stamp}` }
    await owner.ok('PATCH', `/core/companies/${id}`, change, { 'If-Match': `"${String(version)}"` })
    await button(page, 'ذخیره').click()
    await expect(page.getByRole('dialog')).toContainText('کس دیگری همین را تغییر داده است')
    await expect(field(page, 'نام شرکت')).toHaveValue(`نوشتهٔ من ${stamp}`)
    expect((await owner.ok('GET', `/core/companies/${id}`))['name']).toBe(change.name)

    await button(page, 'خواندن نسخهٔ تازه').click()
    await expect(card(page, change.name)).toBeVisible()
  })

  test('read-only business: banner, buttons off, and the server refuses anyway', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const session = stack.session('frozenOwner')
    await enter(context, session)
    await page.goto(stack.url('frozen', '/settings/companies'))
    await expect(page.getByText('فقط می‌توانید ببینید.')).toBeVisible()
    await expect(button(page, 'ساخت شرکت')).toBeDisabled()
    const { status, body } = await session.call('POST', '/core/roles', { name: 'نقش', permissions: [] })
    expect([status, body['code']]).toEqual([423, 'core.tenant.read_only'])

    // کسب‌وکار وسط کار فقط‌خواندنی می‌شود: صفحه هنوز نمی‌داند و پاسخ ۴۲۳ آن را خبر می‌کند
    await page.route(
      '**/api/v1/me',
      async (route) => {
        const answer = await passOn(route)
        const me = (await answer.json()) as { tenant: Json }
        await route.fulfill({ response: answer, json: { ...me, tenant: { ...me.tenant, status: 'active' } } })
      },
      { times: 1 },
    )
    await page.goto(stack.url('frozen', '/settings/companies'))
    await newCompanyForm(page, 'شرکت دیرهنگام')
    await button(page, 'ذخیره').click()
    await expect(page.getByRole('dialog').getByRole('alert')).toContainText('حساب فقط خواندنی است')
    await expect(page.getByText('فقط می‌توانید ببینید.')).toBeVisible()
    await expect(button(page, 'ذخیره')).toBeDisabled()
    await expect(field(page, 'نام شرکت')).toHaveValue('شرکت دیرهنگام')
  })
})

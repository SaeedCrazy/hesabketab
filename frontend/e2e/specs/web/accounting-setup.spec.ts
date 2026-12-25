import type { Page } from '@playwright/test'
import { text, type Json, type Session } from '../../stack/client.ts'
import { button, choose, enter, expect, field, newCode, pick, sent, test } from '../../fixtures/web.ts'
import { jalaliYear } from '../../fixtures/year.ts'

const dialog = (page: Page) => page.getByRole('dialog')
const account = async (session: Session, company: string, code: string): Promise<Json | undefined> => {
  const tree = await session.ok('GET', `/ledger/companies/${company}/accounts/tree`)
  return (tree['accounts'] as Json[]).find((one) => one['code'] === code)
}
/** پنجرهٔ یک حساب از جست‌وجوی کد آن */
async function openAccount(page: Page, code: string, name: string): Promise<void> {
  await page.getByRole('searchbox').fill(code)
  await button(page, `${code} ${name}`).click()
  await expect(dialog(page)).toBeVisible()
}

test.describe('web: a company that is not ready yet', () => {
  test('home names every unfinished step and each link opens the page that finishes it', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    test.setTimeout(60_000)
    const owner = stack.session('owner')
    const name = `شروع تازه ${String(Date.now())}`
    const id = await stack.bareCompany(name)
    await enter(context, owner)
    await page.goto('/')
    await choose(page, name)
    const tasks = page.locator('.card').filter({ has: page.getByRole('heading', { name: 'پیش از نخستین سند' }) })
    for (const [task, title] of [
      ['سال مالی جاری را باز کنید.', 'سال و دورهٔ مالی'],
      ['حساب‌های پیش‌فرض را کامل کنید.', 'حساب‌های پیش‌فرض'],
      ['کدینگ حساب‌ها را بسازید.', 'کدینگ حساب‌ها'],
    ] as const) {
      await page.goto('/')
      await tasks.getByRole('link', { name: task }).click()
      await expect(page.getByRole('heading', { level: 1 }), task).toHaveText(title)
    }

    // کدینگ آماده هنوز نمونه است و همین گفته می‌شود
    const template = page.locator('.card').filter({ has: button(page, 'ساختن کدینگ') })
    await expect(template).toContainText('نمونه؛ هنوز تأیید نشده')
    await expect(template).toContainText('حسابدار شما آن را ببیند')
    await button(template, 'ساختن کدینگ').click()
    await expect(button(page, '۱ دارایی‌های جاری')).toBeVisible()
    expect(await account(owner, id, '1101')).toMatchObject({ name: 'صندوق', kind: 'posting' })

    await page.goto('/settings/accounting/fiscal-years')
    await button(page, 'ساخت سال مالی').click()
    await button(dialog(page), 'ساخت سال مالی').click()
    await expect(dialog(page)).toBeHidden()
    await page.goto('/')
    await expect(tasks).toContainText('همه چیز برای ثبت سند آماده است.')
    await expect(tasks.getByRole('link')).toHaveCount(0)
  })

  test('the pages of the steps exist; an address that does not is called so', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    await enter(context, stack.session('owner'))
    await page.goto('/settings/accounting/nowhere')
    await expect(page.getByRole('heading', { level: 1 })).toHaveText('صفحه پیدا نشد')
  })

  test('the chart of another company is copied with its own accounts', async ({ page, context, problems, stack }) => {
    void problems
    const owner = stack.session('owner')
    const stamp = String(Date.now())
    const from = `کدینگ مرتب ${stamp}`
    await stack.account(await stack.company(from), '1188', `صندوق شعبه ${stamp}`)
    const name = `رونوشت ${stamp}`
    const id = await stack.bareCompany(name)
    await enter(context, owner)
    await page.goto('/settings/accounting/chart')
    await choose(page, name)
    await page.getByRole('combobox', { name: 'رونوشت از' }).selectOption({ label: from })
    await button(page, 'رونوشت بردار').click()
    await page.getByRole('searchbox').fill('۱۱۸۸')
    await expect(button(page, `۱۱۸۸ صندوق شعبه ${stamp}`)).toBeVisible()
    expect(await account(owner, id, '1188')).toMatchObject({ name: `صندوق شعبه ${stamp}` })
  })
})

test.describe('web: what is saved in the accounting settings is what comes back', () => {
  test('accounts of a trade: a sample is called a sample, and what stands in the way is named', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const owner = stack.session('owner')
    const name = `کافه ${String(Date.now())}`
    const id = await stack.company(name)
    // کاربر حسابی با همان کد ساخته و بعد خاموشش کرده است
    const parent = await account(owner, id, '71')
    const body = { code: '7104', name: 'بهای نوشیدنی', parent_id: parent?.['id'], kind: 'posting' }
    const made = await owner.ok('POST', `/ledger/companies/${id}/accounts`, body)
    const version = { 'If-Match': `"${String(made['row_version'])}"` }
    await owner.ok('PATCH', `/ledger/accounts/${text(made, 'id')}`, { is_active: false }, version)

    await enter(context, owner)
    await page.goto('/settings/accounting/chart')
    await choose(page, name)
    await button(page, 'حساب‌های ویژهٔ صنف').click()
    const trade = (title: string) => dialog(page).getByRole('listitem').filter({ hasText: title })
    const cafe = trade('افزونهٔ کدینگ کافه و رستوران')
    await expect(cafe).toContainText('نمونه؛ هنوز تأیید نشده')
    await button(cafe, 'افزودن').click()
    const alert = dialog(page).getByRole('alert')
    await expect(alert).toContainText('این حساب‌ها از پیش در کدینگ شما هست')
    await expect(alert).toContainText('۷۱۰۴')

    const apparel = trade('افزونهٔ کدینگ کفش و پوشاک')
    await button(apparel, 'افزودن').click()
    await expect(apparel).toContainText('اضافه شده')
    expect(await account(owner, id, '6111')).toMatchObject({ name: 'فروش کفش' })
    await page.reload()
    await page.getByRole('searchbox').fill('فروش کفش')
    await expect(button(page, '۶۱۱۱ فروش کفش')).toBeVisible()
  })

  test('an account: what is asked with it, and its new place', async ({ page, context, problems, stack }) => {
    void problems
    const owner = stack.session('owner')
    const name = `جابه‌جایی ${String(Date.now())}`
    const id = await stack.company(name)
    await stack.account(id, '1177', 'سپردهٔ اجاره')
    await enter(context, owner)
    await page.goto('/settings/accounting/chart')
    await choose(page, name)

    await openAccount(page, '۱۱۷۷', 'سپردهٔ اجاره')
    const rules = page.getByRole('dialog', { name: 'چیزهایی که با ثبت پرسیده می‌شود' })
    const costCentre = rules.getByRole('combobox', { name: 'مرکز هزینه' })
    await button(page, 'چیزهایی که با ثبت پرسیده می‌شود').click()
    await expect(costCentre).toHaveValue('forbidden')
    await costCentre.selectOption({ label: 'لازم است' })
    await button(rules, 'ذخیره').click()
    await expect(rules).toBeHidden()
    const { id: accountId } = (await account(owner, id, '1177')) ?? {}
    expect(await owner.ok('GET', `/ledger/accounts/${String(accountId)}/dimension-rules`)).toMatchObject({
      rules: { cost_center: 'required' },
    })
    await page.reload()
    await openAccount(page, '۱۱۷۷', 'سپردهٔ اجاره')
    await button(page, 'چیزهایی که با ثبت پرسیده می‌شود').click()
    await expect(costCentre).toHaveValue('required')
    await page.keyboard.press('Escape')

    await button(page, 'جابه‌جا کردن').click()
    const move = page.getByRole('dialog', { name: 'جابه‌جا کردن' })
    await pick(move, 'گروه تازه', 'سایر دریافتنی', '۱۳ سایر دریافتنی‌ها')
    await field(move, 'کد تازه (اختیاری)').fill('۱۳۷۷')
    await button(move, 'جابه‌جا کن').click()
    await expect(move).toBeHidden()
    await page.reload()
    await openAccount(page, '۱۳۷۷', 'سپردهٔ اجاره')
    await expect(dialog(page)).toContainText('سایر دریافتنی‌ها')
    const group = await account(owner, id, '13')
    expect(await account(owner, id, '1377')).toMatchObject({ id: accountId, parent_id: group?.['id'] })
    expect(await account(owner, id, '1177')).toBeUndefined()
  })

  test('a default account changes now, or from a day to come', async ({ page, context, problems, stack }) => {
    void problems
    const owner = stack.session('owner')
    const name = `پیش‌فرض ${String(Date.now())}`
    const id = await stack.company(name)
    await enter(context, owner)
    await page.goto('/settings/accounting/mapping')
    await choose(page, name)
    const [key] = (await owner.ok('GET', '/ledger/posting-keys?limit=200'))['data'] as [Json]
    const title = text(key, 'name_fa')
    const kinds = key['expected_account_types'] as string[]
    const { accounts } = await owner.ok('GET', `/ledger/companies/${id}/accounts/tree`)
    const [now, later] = (accounts as Json[]).filter(
      (one) => one['kind'] === 'posting' && one['is_active'] === true && kinds.includes(String(one['account_type'])),
    ) as [Json, Json]
    const row = page.getByRole('listitem').filter({ has: page.getByText(title, { exact: true }) })
    const fa = (code: unknown) => String(code).replace(/\d/gu, (d) => '۰۱۲۳۴۵۶۷۸۹'[Number(d)] ?? d)
    const requests = sent(page, 'PATCH', /\/ledger\/posting-rules\//u)

    await button(row, 'تغییر').click()
    await pick(dialog(page), 'حساب', fa(now['code']), new RegExp(`^${fa(now['code'])} `, 'u'))
    await button(dialog(page), 'ذخیره').click()
    await expect(dialog(page)).toBeHidden()
    await page.reload()
    await expect(row).toContainText(text(now, 'name'))

    await button(row, 'تغییر').click()
    await pick(dialog(page), 'حساب', fa(later['code']), new RegExp(`^${fa(later['code'])} `, 'u'))
    const from = field(dialog(page), 'از چه روزی؟ (اختیاری)')
    await from.fill('۱۴۰۰/۰۱/۰۱') // روزی که گذشته است
    await button(dialog(page), 'ذخیره').click()
    await expect(dialog(page)).toContainText('روزی بعد از امروز بنویسید.')
    await from.fill('۱۴۲۰/۰۱/۰۱')
    await button(dialog(page), 'ذخیره').click()
    await expect(dialog(page)).toBeHidden()
    await page.reload()
    await expect(row).toContainText(text(now, 'name')) // تا آن روز همان حساب پیشین است
    await expect(row).toContainText(`از ۱۴۲۰/۰۱/۰۱: ${text(later, 'name')}`)
    expect(requests.map(({ body }) => body)).toEqual([
      { account_id: now['id'] },
      { successor_account_id: later['id'], valid_to: '2041-03-19' },
    ])
  })

  test('two cost centres that are one: the survivor stays and the other is marked', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const owner = stack.session('owner')
    const stamp = newCode()
    const { data: types } = await owner.ok('GET', '/ledger/dimension-types?limit=200')
    const type = text((types as Json[]).find(({ code }) => code === 'cost_center') ?? {}, 'id')
    const make = (code: string, name: string) =>
      owner.ok('POST', `/ledger/dimension-types/${type}/values`, { code: `${stamp}-${code}`, name })
    const loser = await make('1', `فروشگاه مركزي ${stamp}`)
    const winner = await make('2', `فروشگاه مرکزی اصلی ${stamp}`)
    await enter(context, owner)
    await page.goto('/settings/accounting/dimensions')
    await page.getByRole('combobox', { name: 'نوع' }).selectOption({ label: 'مرکز هزینه' })
    await page.getByRole('searchbox').fill(stamp)
    const rowOf = (code: string) =>
      page
        .getByRole('row')
        .filter({ has: page.getByText(`${stamp}-${code}`.replace(/\d/gu, (d) => '۰۱۲۳۴۵۶۷۸۹'[Number(d)] ?? d)) })
    await button(rowOf('1'), 'یکی کردن').click()
    await expect(dialog(page)).toContainText('این کار برگشت ندارد.')
    await pick(dialog(page), 'کدام بماند؟', `اصلی ${stamp}`, `فروشگاه مرکزی اصلی ${stamp}`)
    await button(dialog(page), 'یکی کن').click()
    await expect(dialog(page)).toBeHidden()
    await expect(rowOf('1')).toContainText('یکی‌شده با مورد دیگر')
    await expect(rowOf('1').getByRole('button')).toHaveCount(0)
    await expect(button(rowOf('2'), 'ویرایش')).toBeVisible()
    const { data: values } = await owner.ok('GET', `/ledger/dimension-types/${type}/values?q=${stamp}&limit=50`)
    const saved = (id: unknown) => (values as Json[]).find((one) => one['id'] === id)
    expect(saved(loser['id'])).toMatchObject({ merged_into_id: winner['id'] })
    expect(saved(winner['id'])).toMatchObject({ merged_into_id: null, is_active: true })
  })

  test('the next fiscal year starts the day after the last one and has its twelve months', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const owner = stack.session('owner')
    const [current, next] = [jalaliYear(), jalaliYear(1)]
    const name = `سال بعد ${String(Date.now())}`
    const id = await stack.company(name)
    await enter(context, owner)
    await page.goto('/settings/accounting/fiscal-years')
    await choose(page, name)
    await expect(page.getByRole('table').getByRole('row')).toHaveCount(2)
    await button(page, 'ساخت سال مالی').click()
    await expect(field(dialog(page), 'روز شروع')).toHaveValue(next.first)
    await expect(field(dialog(page), 'روز پایان')).toHaveValue(next.last)
    await button(dialog(page), 'ساخت سال مالی').click()
    await expect(dialog(page)).toBeHidden()
    const { data } = await owner.ok('GET', `/ledger/companies/${id}/fiscal-years`)
    expect((data as Json[]).map((year) => [year['start_date'], year['end_date']]).sort()).toEqual([
      [current.start_date, current.end_date],
      [next.start_date, next.end_date],
    ])
    await page.goto('/settings/accounting/fiscal-years')
    const year = page.getByRole('row').filter({ hasText: next.first })
    await expect(year).toContainText('باز')
    await year.getByRole('link').click()
    await expect(page.getByRole('table').getByRole('row')).toHaveCount(13)
  })
})

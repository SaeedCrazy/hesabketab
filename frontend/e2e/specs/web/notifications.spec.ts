import { button, enter, expect, test } from '../../fixtures/web.ts'

test.describe('web: notifications', () => {
  test('the bell rings live, without a reload and long before the next poll', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems
    const { session, person } = await stack.newcomer('سمیرا نمونه', ['member'])
    await enter(context, session)
    const stream = page.waitForRequest(/\/api\/v1\/events\/stream\?/u)
    await page.goto('/profile')
    expect((await stream).url()).not.toMatch(/token|session/u)
    const bell = page.getByTestId('bell')
    await expect(bell).toBeVisible()
    const before = (await bell.getAttribute('aria-label')) ?? ''

    // ورود از دستگاه دیگر خبر امنیتی می‌فرستد
    await stack.reception.enterWithPassword(stack.state.tenants.main.slug, person)
    await expect(bell).not.toHaveAttribute('aria-label', before, { timeout: 15_000 }) // نوبت پرسش بعدی ۳۰ ثانیه است
    await expect(bell).toHaveAttribute('aria-label', /اعلان خوانده‌نشده/u)

    await bell.click()
    await expect(page.getByText('ورود جدید').first()).toBeVisible()
    await button(page, 'همه را خواندم').click()
    await expect(bell).toHaveAttribute('aria-label', 'اعلان‌ها')
    await expect(button(page, 'خواندم')).toHaveCount(0)
  })

  test('when the stream is down the page asks by itself', async ({ page, context, problems, stack }) => {
    test.setTimeout(75_000)
    const { session, person } = await stack.newcomer('داوود نمونه', ['member'])
    await enter(context, session)
    await page.route('**/api/v1/events/stream**', (route) => route.abort())
    await page.goto('/profile')
    const bell = page.getByTestId('bell')
    await expect(bell).toBeVisible()
    const before = (await bell.getAttribute('aria-label')) ?? ''
    await stack.reception.enterWithPassword(stack.state.tenants.main.slug, person)
    await expect(bell).not.toHaveAttribute('aria-label', before, { timeout: 45_000 })
    expect(problems.filter((line) => !line.includes('ERR_FAILED'))).toEqual([])
    problems.length = 0
  })
})

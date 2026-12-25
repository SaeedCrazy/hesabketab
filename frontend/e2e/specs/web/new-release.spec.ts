import { button, enter, expect, menu, test } from '../../fixtures/web.ts'

/** بی `problems`: خطای نبودن فایل در کنسول خود موضوع آزمون است */
test.describe('web: the file of a page is not there', () => {
  const PAGE = /\/assets\/RolesPage-[^/]+\.js$/u

  test('after a new release the page is loaded again once, by itself', async ({ page, context, stack }) => {
    await enter(context, stack.session('owner'))
    await page.goto('/')
    await expect(menu(page)).toBeVisible()
    let old = true
    await page.route(PAGE, (route) => (old ? route.fulfill({ status: 404, body: '' }) : route.continue()))
    // از لحظه‌ای که خود صفحه از نو خواسته شد، سرور نسخهٔ تازه را می‌دهد. رویداد `load` دیر است: صفحهٔ تازه فایلش را زودتر می‌خواهد
    await page.route(
      (url) => url.pathname === '/settings/roles',
      (route) => {
        old = false
        return route.continue()
      },
    )
    await menu(page).getByRole('link', { name: 'نقش‌ها' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'نقش‌ها' })).toBeVisible()
    await expect(page).toHaveURL('/settings/roles')
    expect(old).toBe(false)
    expect(await page.evaluate(() => sessionStorage.getItem('hk.reloaded'))).toBeNull()
  })

  test('without a network it says so, and goes on from there when the network is back', async ({
    page,
    context,
    stack,
  }) => {
    await enter(context, stack.session('owner'))
    await page.goto('/')
    await expect(menu(page)).toBeVisible()
    await context.setOffline(true)
    await menu(page).getByRole('link', { name: 'نقش‌ها' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'سرور در دسترس نیست' })).toBeAttached()
    await button(page, 'تلاش دوباره').click()
    await expect(button(page, 'تلاش دوباره')).toBeEnabled()
    await context.setOffline(false)
    await button(page, 'تلاش دوباره').click()
    await expect(page.getByRole('heading', { level: 1, name: 'نقش‌ها' })).toBeVisible()
    await expect(page).toHaveURL('/settings/roles')
  })
})

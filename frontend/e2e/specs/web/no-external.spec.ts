import { PAGES } from '../../fixtures/pages.ts'
import { enter, expect, test } from '../../fixtures/web.ts'

test.describe('INV-ARCH-10: the web app works without the internet', () => {
  test('every page asks only its own server, and scripts, styles and fonts come from there too', async ({
    page,
    context,
    problems,
    stack,
  }) => {
    void problems // درخواست بیرونی همان‌جا بسته و ثبت می‌شود
    test.slow()
    const asked = new Map<string, Set<string>>()
    context.on('request', (request) => {
      const { protocol, host } = new URL(request.url())
      if (protocol === 'data:' || protocol === 'blob:') return
      const kinds = asked.get(host) ?? new Set()
      asked.set(host, kinds.add(request.resourceType()))
    })
    await page.goto('/login')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    await enter(context, stack.session('owner'))
    for (const { path, ready } of PAGES) {
      await page.goto(path)
      await expect(ready(page)).toBeVisible()
    }
    expect([...asked.keys()]).toEqual([new URL(stack.url('main')).host])
    expect([...(asked.values().next().value ?? [])]).toEqual(
      expect.arrayContaining(['script', 'stylesheet', 'font', 'fetch']),
    )
  })

  test('the policy of the page blocks a script or a request to elsewhere', async ({ page, problems }) => {
    await page.goto('/login')
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
    const outcome = await page.evaluate(async () => {
      const script = document.createElement('script')
      script.src = 'https://elsewhere.test/a.js'
      const blocked = new Promise<string>((resolve) => {
        document.addEventListener('securitypolicyviolation', (e) => {
          if (e.blockedURI.includes('a.js')) resolve(e.effectiveDirective)
        })
      })
      document.head.append(script)
      const request = await fetch('https://elsewhere.test/x').then(
        () => 'sent',
        () => 'refused',
      )
      return [await blocked, request]
    })
    expect(outcome).toEqual(['script-src-elem', 'refused'])
    // خود مرورگر آن را بسته است و هیچ درخواستی بیرون نرفته است
    expect(problems.filter((line) => line.startsWith('external request'))).toEqual([])
    expect(problems.length).toBeGreaterThan(0)
    problems.length = 0
  })
})

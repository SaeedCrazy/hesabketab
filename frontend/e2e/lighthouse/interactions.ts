import { chromium, type Page } from '@playwright/test'
import { chromiumPath } from '../stack/browser.ts'
import { text, type Session } from '../stack/client.ts'

/**
 * INP در اجرای خودکار: Lighthouse فقط باز شدن صفحه را می‌سنجد، پس کارهای کاربر این‌جا روی همان «دستگاه مرجع وب» (پردازندهٔ
 * چهار برابر کندتر) انجام و با Event Timing خود مرورگر اندازه گرفته می‌شود. صفحه‌ها پرکارترین‌های این بخش‌اند.
 */
const CPU_SLOWDOWN = 4
/** مرورگر رویداد کوتاه‌تر از این را گزارش نمی‌کند */
const SHORTEST_MS = 16

interface Watched {
  hkInteractions: { inputs: number; durations: number[] }
}

export interface Interaction {
  what: string
  /** کندترین پاسخ این کار، میلی‌ثانیه */
  slowest: number
}

/** از پیش از نخستین اسکریپت صفحه گوش می‌دهد */
function watch(shortest: number): void {
  const seen: Watched['hkInteractions'] = { inputs: 0, durations: [] }
  Object.assign(window, { hkInteractions: seen } satisfies Watched)
  for (const input of ['pointerdown', 'keydown']) addEventListener(input, () => (seen.inputs += 1), true)
  new PerformanceObserver((list) => {
    for (const entry of list.getEntries()) {
      if ('interactionId' in entry && entry.interactionId) seen.durations.push(entry.duration)
    }
  }).observe({ type: 'event', durationThreshold: shortest, buffered: true } as PerformanceObserverInit)
}

export async function interactions(origin: string, owner: Session): Promise<Interaction[]> {
  const role = await owner.ok('POST', '/core/roles', { name: `نقش سنجش ${String(Date.now())}`, permissions: [] })
  const browser = await chromium.launch({ executablePath: chromiumPath() })
  try {
    const context = await browser.newContext({
      locale: 'fa-IR',
      timezoneId: 'Asia/Tehran',
      viewport: { width: 412, height: 823 },
      extraHTTPHeaders: { Cookie: cookieHeader(owner) },
    })
    const page = await context.newPage()
    await page.addInitScript(watch, SHORTEST_MS)
    const devtools = await context.newCDPSession(page)
    await devtools.send('Emulation.setCPUThrottlingRate', { rate: CPU_SLOWDOWN })
    const found: Interaction[] = []
    const measure = async (what: string, act: () => Promise<void>): Promise<void> => {
      const before = await page.evaluate(() => (window as unknown as Watched).hkInteractions.inputs)
      await act()
      await page.waitForTimeout(500) // مرورگر زمان هر کار را پس از قاب بعدی گزارش می‌کند
      const { inputs, durations } = await page.evaluate(() => {
        const { hkInteractions: seen } = window as unknown as Watched
        return { inputs: seen.inputs, durations: seen.durations.splice(0) }
      })
      if (inputs === before) throw new Error(`the page got no input: ${what}`)
      found.push({ what, slowest: Math.max(SHORTEST_MS, ...durations) })
    }
    await chart(page, origin, measure)
    await permissions(page, `${origin}/settings/roles/${text(role, 'id')}`, measure)
    return found
  } finally {
    await browser.close()
  }
}

type Measure = (what: string, act: () => Promise<void>) => Promise<void>

/** کلیدهای فارسی را Playwright نمی‌شناسد و متن را بی رویداد صفحه‌کلید می‌گذارد؛ این‌جا هر حرف یک فشار واقعی کلید است */
async function write(page: Page, words: string): Promise<void> {
  const devtools = await page.context().newCDPSession(page)
  for (const letter of words) {
    await devtools.send('Input.dispatchKeyEvent', { type: 'keyDown', key: letter, text: letter })
    await devtools.send('Input.dispatchKeyEvent', { type: 'keyUp', key: letter })
    await page.waitForTimeout(100)
  }
  await devtools.detach()
}

/** درخت حساب‌ها: بیش از صد ردیف که با هر حرف جست‌وجو دوباره ساخته می‌شود */
async function chart(page: Page, origin: string, measure: Measure): Promise<void> {
  await page.goto(`${origin}/settings/accounting/chart`)
  const main = page.getByRole('main')
  await main.getByRole('listitem').first().waitFor()
  await measure('chart: open a group', () => main.getByRole('button', { expanded: false }).first().click())
  const search = main.getByRole('searchbox')
  await search.click()
  await measure('chart: search', () => write(page, 'حساب'))
  await measure('chart: clear the search', () => search.press('Control+A').then(() => search.press('Delete')))
  await measure('chart: open a form', () => main.getByRole('button', { name: 'گروه تازه' }).click())
  await measure('chart: close the form', () => page.keyboard.press('Escape'))
}

/** ۲۸۳ مجوز در یک صفحه */
async function permissions(page: Page, url: string, measure: Measure): Promise<void> {
  await page.goto(url)
  const main = page.getByRole('main')
  const search = main.getByRole('searchbox')
  await search.waitFor()
  await search.click()
  await measure('role: search', () => write(page, 'دی')) // «دیدن …» در بیشتر مجوزها هست
  await measure('role: open a module', () => main.getByRole('button', { expanded: false }).first().click())
  await measure('role: choose a permission', () => main.getByRole('checkbox').first().click())
  await search.press('End')
  await measure('role: a longer search', () => write(page, 'دن ن')) // نتیجهٔ کوتاه‌تر خودش باز می‌شود
  await measure('role: clear the search', () => search.press('Control+A').then(() => search.press('Delete')))
  await measure('menu: open', () => page.getByRole('banner').getByRole('button').first().click())
}

export const cookieHeader = (session: Session): string =>
  [...session.cookies].map(([name, value]) => `${name}=${value}`).join('; ')

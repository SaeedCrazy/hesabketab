import { mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { join } from 'node:path'
import { chromiumPath } from '../stack/browser.ts'
import { Session } from '../stack/client.ts'
import { PORTS } from '../stack/ports.ts'
import { accepts, listening, run, start, stop, type Service } from '../stack/process.ts'
import { readState } from '../stack/state.ts'
import { cookieHeader, interactions } from './interactions.ts'

/**
 * بودجهٔ سرعت برنامهٔ وب (۰۱ §۵-۲۳-۹، INV-FE-06) روی خروجی build و همان نصب زندهٔ E2E:
 * - باز شدن سرد صفحه با Lighthouse CI: صفحهٔ ورود برای مهمان، خانه و درخت حساب‌ها برای مالک؛
 * - پاسخ به کار کاربر (INP) با `interactions.ts`.
 *
 * با `HK_E2E_REUSE=1` نصبی که خودتان بالا آورده‌اید سنجیده می‌شود؛ ساختن نقش عامل دوم تازه می‌خواهد، پس نصب نباید بیش از
 * ۱۵ دقیقه عمر داشته باشد.
 */
const RTT_MS = 80
/**
 * «دستگاه مرجع وب»: اندروید میان‌رده روی 4G، ۹ مگابیت بر ثانیه و ۸۰ میلی‌ثانیه. کندی واقعاً اعمال می‌شود؛ حالت `simulate` زمان
 * رسیدن فایل‌های JS را در LCP یک برنامهٔ تک‌صفحه‌ای نمی‌بیند و صفحه‌ای را که ۱٫۹ ثانیه می‌برد ۰٫۴ ثانیه می‌خواند.
 */
const DEVICE = {
  requestLatencyMs: RTT_MS,
  downloadThroughputKbps: 9_000,
  uploadThroughputKbps: 9_000,
  cpuSlowdownMultiplier: 4,
} as const
/** DevTools تأخیر را به هر درخواست می‌دهد، نه به ساختن اتصال (DNS، TCP و TLS)؛ سه رفت‌وبرگشت آن از بودجه کم می‌شود */
const BUDGET = { lcp: 2_500 - 3 * RTT_MS, cls: 0.05, inp: 200 } as const
const RUNS = 3

const home = join(import.meta.dirname, '..')
const folder = join(home, 'test-results', 'lighthouse')
const reports = join(folder, '.lighthouseci')
const lhci = createRequire(join(home, '..', 'package.json')).resolve('@lhci/cli/src/cli.js')

function lighthouse(command: 'collect' | 'assert', name: string, options: object, ...flags: string[]): void {
  const file = join(folder, `${name}.json`)
  writeFileSync(file, JSON.stringify({ ci: { [command]: options } }), { mode: 0o600 })
  console.log(run(process.execPath, [lhci, command, `--config=${file}`, ...flags], process.env, { cwd: folder }))
}

function open(name: string, urls: readonly string[], headers: Record<string, string>): void {
  const settings = {
    onlyCategories: ['performance'],
    formFactor: 'mobile',
    throttlingMethod: 'devtools',
    throttling: DEVICE,
    chromeFlags: '--headless=new --no-sandbox --lang=fa-IR',
    extraHeaders: headers,
  }
  const options = { url: urls, numberOfRuns: RUNS, chromePath: chromiumPath(), settings }
  lighthouse('collect', name, options, '--additive')
}

interface Report {
  requestedUrl: string
  finalDisplayedUrl: string
  audits: Record<string, { numericValue?: number }>
}

/** صفحه‌ای که به جای دیگری رفته باشد (مثلاً به ورود) سنجیده نشده است */
function loaded(): Report[] {
  const files = readdirSync(reports).filter((name) => /^lhr-.*\.json$/u.test(name))
  const found = files.map((name) => JSON.parse(readFileSync(join(reports, name), 'utf8')) as Report)
  for (const { requestedUrl, finalDisplayedUrl } of found) {
    if (requestedUrl !== finalDisplayedUrl) throw new Error(`${requestedUrl} went to ${finalDisplayedUrl}`)
  }
  return found
}

function show(reports: readonly Report[]): void {
  for (const url of new Set(reports.map(({ requestedUrl }) => requestedUrl))) {
    const of = (audit: string) =>
      median(reports.filter((r) => r.requestedUrl === url).map(({ audits }) => audits[audit]?.numericValue ?? NaN))
    const [lcp, cls] = [of('largest-contentful-paint').toFixed(0), of('cumulative-layout-shift').toFixed(3)]
    console.log(`${url}: LCP ${lcp} ms, CLS ${cls}, blocked ${of('total-blocking-time').toFixed(0)} ms`)
  }
}

const median = (values: number[]): number => values.toSorted((a, b) => a - b)[Math.floor(values.length / 2)] ?? NaN

/** نشست این اجرا با پایگاه داده‌اش از میان می‌رود؛ با این حال در گزارشی که از CI بیرون می‌رود نمی‌ماند */
function forget(secrets: Iterable<string>): void {
  for (const name of readdirSync(folder)) if (name.endsWith('.json')) rmSync(join(folder, name))
  for (const name of readdirSync(reports)) {
    const file = join(reports, name)
    let text = readFileSync(file, 'utf8')
    for (const secret of secrets) text = text.replaceAll(secret, 'removed')
    writeFileSync(file, text)
  }
}

async function measure(): Promise<boolean> {
  const state = readState()
  const { slug } = state.tenants.main
  const origin = `http://${slug}.localhost:${String(state.webPort)}`
  const owner = new Session(state.apiPort, slug)
  for (const [name, value] of Object.entries(state.sessions.owner ?? {})) owner.cookies.set(name, value)

  const slow: string[] = []
  for (const { what, slowest } of await interactions(origin, owner)) {
    console.log(`${what}: ${String(slowest)} ms`)
    if (slowest > BUDGET.inp) slow.push(what)
  }
  if (slow.length > 0) console.error(`slower than ${String(BUDGET.inp)} ms: ${slow.join(', ')}`)

  try {
    open('guest', [`${origin}/login`], {})
    open('owner', [`${origin}/`, `${origin}/settings/accounting/chart`], { Cookie: cookieHeader(owner) })
    show(loaded())
    const assertions = {
      'largest-contentful-paint': ['error', { maxNumericValue: BUDGET.lcp, aggregationMethod: 'median' }],
      'cumulative-layout-shift': ['error', { maxNumericValue: BUDGET.cls, aggregationMethod: 'pessimistic' }],
    }
    lighthouse('assert', 'budget', { assertions })
  } finally {
    forget([...owner.cookies.values()])
  }
  return slow.length === 0
}

rmSync(folder, { recursive: true, force: true })
mkdirSync(reports, { recursive: true })
let stack: Service | undefined
try {
  if (process.env.HK_E2E_REUSE !== '1') {
    const port = Number(process.env.HK_E2E_WEB_PORT ?? PORTS.web)
    if (await accepts(port)) throw new Error(`port ${String(port)} is in use; close that server or set HK_E2E_REUSE=1`)
    const log = join(folder, 'stack.log')
    stack = start('stack', process.execPath, [join(home, 'stack', 'main.ts')], process.env, log, home)
    await listening(stack, port, 240_000)
  }
  process.exitCode = (await measure()) ? 0 : 1
} finally {
  if (stack) await stop(stack, 20_000)
}

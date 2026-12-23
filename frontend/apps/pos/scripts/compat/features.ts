/**
 * جدول قابلیت‌هایی که Chromium 88 ندارد، برای `scan.ts` (ADR 0005). منبع: `@mdn/browser-compat-data` (CC0-1.0؛ فقط هنگام
 * build، چیزی از آن وارد bundle نمی‌شود). فهرست دستی همیشه چیزی را جا می‌گذارد؛ این‌جا هر ویژگی، at-rule، selector و
 * قابلیت media و هر سازنده، تابع ایستا و متد سازندهٔ وب از همان دادهٔ نسخه‌دار خوانده می‌شود. مقدارهای CSS در
 * `CSS_CHECKS` اسکنر دستی‌اند، چون دادهٔ MDN برای مقدارها نام یکدست ندارد.
 *
 * همان artifact هم در Chromium رومیزی و هم در Android WebView اجرا می‌شود، پس قابلیتی «هست» که هر دو در ۸۸ دارند.
 * WebView چیزهایی را ندارد که Chrome همان نسخه دارد: `SharedWorker`، `Notification`، WebUSB و `getDirectory` (تا ۱۰۹).
 */
import { createRequire } from 'node:module'
import type { CompatData, CompatStatement, Identifier, SimpleSupportStatement } from '@mdn/browser-compat-data/types'

export const TARGET_CHROME = 88
/** در هیچ نسخهٔ پایدار Chrome نیست */
export const NEVER = 999

const bcd = createRequire(import.meta.url)('@mdn/browser-compat-data') as CompatData

const version = (v: string | false | null | undefined): number => {
  const n = typeof v === 'string' ? Number.parseFloat(v.replace('≤', '')) : Number.NaN // WebView: «4.4.3»
  return Number.isNaN(n) ? NEVER : n
}

type Browser = 'chrome' | 'webview_android'
const BROWSERS: readonly Browser[] = ['chrome', 'webview_android']

function statements(compat: CompatStatement | undefined, browser: Browser): SimpleSupportStatement[] {
  const s = compat?.support[browser]
  return s === undefined ? [] : Array.isArray(s) ? s : [s]
}

/** بی پیشوند، پرچم یا نام دیگر. پشتیبانی ناقصی که ۸۸ داشته است هم پشتیبانی است. */
function minVersion(compat: CompatStatement | undefined, browser: Browser): number | null {
  const all = statements(compat, browser)
  if (all.length === 0) return null
  const plain = all.filter((s) => !s.prefix && !s.flags && !s.alternative_name)
  const works = plain.filter((s) => version(s.version_removed) > TARGET_CHROME)
  return works.length === 0 ? NEVER : Math.min(...works.map((s) => version(s.version_added)))
}

/** کمینهٔ نسخه‌ای که هم Chrome و هم WebView دارند */
function minChrome(compat: CompatStatement | undefined): number | null {
  const all = BROWSERS.map((b) => minVersion(compat, b)).filter((v) => v !== null)
  return all.length === 0 ? null : Math.max(...all)
}

function late(node: Identifier): Map<string, number> {
  const out = new Map<string, number>()
  for (const [name, child] of Object.entries(node)) {
    if (name === '__compat') continue
    const v = minChrome((child as Identifier).__compat)
    if (v !== null && v > TARGET_CHROME) out.set(name, v)
  }
  return out
}

// ---------------------------------------------------------------------------------------------------- CSS

const css = bcd.css as unknown as Record<'properties' | 'at-rules' | 'selectors', Identifier>

export const LATE_CSS_PROPERTIES: ReadonlyMap<string, number> = new Map([
  ...late(css.properties),
  // MDN: پیش از ۱۲۰ نامش شناخته می‌شد ولی هیچ مقداری اثر نداشت (فقط -webkit-mask)
  ['mask', 120],
])
export const LATE_CSS_AT_RULES: ReadonlyMap<string, number> = late(css['at-rules'])
/** نام شبه‌کلاس و شبه‌عنصر، بی «:» */
export const LATE_CSS_PSEUDOS: ReadonlyMap<string, number> = late(css.selectors)
export const LATE_CSS_MEDIA: ReadonlyMap<string, number> = new Map(
  [...late(css['at-rules'].media as Identifier)].filter(([name]) => !name.includes('_')),
)

/** آیا ۸۸ این ویژگی را می‌شناسد؛ `null` یعنی داده‌ای نیست (ویژگی ناشناخته یا پیشوندی که MDN ثبت نکرده است) */
export function cssPropertyIn88(prop: string): boolean | null {
  if (prop.startsWith('--')) return true
  const direct = css.properties[prop]
  if (direct?.__compat) return !LATE_CSS_PROPERTIES.has(prop)
  if (/^-(?:moz|ms|o)-/u.test(prop)) return false
  if (prop.startsWith('-webkit-')) {
    const base = css.properties[prop.slice('-webkit-'.length)]
    const prefixed = (browser: Browser) =>
      statements(base?.__compat, browser).some(
        (s) =>
          s.prefix === '-webkit-' &&
          !s.flags &&
          version(s.version_added) <= TARGET_CHROME &&
          version(s.version_removed) > TARGET_CHROME,
      )
    if (BROWSERS.every(prefixed)) return true
  }
  return null
}

// ---------------------------------------------------------------------------------------------------- JS

const api = bcd.api
const builtins = (bcd.javascript as unknown as { builtins: Identifier }).builtins

/** سازنده، فضای نام یا تابع سراسری (مثل `Temporal`، `EyeDropper` و `structuredClone`) */
export const LATE_GLOBALS: ReadonlyMap<string, number> = new Map(
  [...late(api), ...late(builtins)].filter(([name]) => /^[A-Za-z]\w*$/u.test(name)),
)

/** شیءهای سراسری که رابطشان در MDN با نام دیگری آمده است */
const INSTANCES: Readonly<Record<string, string>> = {
  navigator: 'Navigator',
  document: 'Document',
  window: 'Window',
  self: 'Window',
  globalThis: 'Window',
  screen: 'Screen',
  performance: 'Performance',
  crypto: 'Crypto',
  history: 'History',
  location: 'Location',
}

const memberName = (key: string) => key.replace(/_static$/u, '')
const isMember = (key: string) => /^[a-zA-Z]\w*$/u.test(key) && !/_(?!static$)/u.test(key)

function members(node: Identifier | undefined, owner: string): [string, number][] {
  if (!node) return []
  return [...late(node)]
    .filter(([key]) => isMember(key) && key !== owner)
    .map(([key, v]): [string, number] => [memberName(key), v])
}

/** عضو تازهٔ یک نام سراسری که خودش در ۸۸ هست: `AbortSignal.timeout`، `Intl.supportedValuesOf`، `crypto.randomUUID` */
export const LATE_STATICS: ReadonlyMap<string, ReadonlyMap<string, number>> = new Map(
  [
    ...Object.keys(builtins).map((o): [string, [string, number][]] => [o, members(builtins[o], o)]),
    ...Object.keys(api).map((o): [string, [string, number][]] => [
      o,
      members(api[o], o).filter(([m]) => `${m}_static` in (api[o] as Identifier)),
    ]),
    ...Object.entries(INSTANCES).map(([name, o]): [string, [string, number][]] => [name, members(api[o], o)]),
  ]
    .map(([owner, list]): [string, Map<string, number>] => [owner, new Map(list)])
    .filter(([, list]) => list.size > 0),
)

/**
 * متدهایی که در هیچ رابط قدیمی نیستند و تازه آمده‌اند، پس `x.name(…)` بی دانستن نوع x هم گواه است: `showPopover`،
 * `moveBefore`، `showNotification`. فقط نام‌های چندواژه‌ای (camelCase)؛ نام تک‌واژه‌ای (`share`، `fetch`، `draw`) در کد
 * برنامه هم رایج است و تنها با نام سراسری‌اش (`navigator.share`) یا در فهرست polyfill شناخته می‌شود.
 */
function lateMethods(): Map<string, number> {
  const seen = new Map<string, number>()
  const shipped = new Set<string>() // دست‌کم در یکی از دو مرورگر آمده است
  const visit = (node: Identifier, owner: string) => {
    for (const [key, child] of Object.entries(node)) {
      if (key === '__compat' || !isMember(key) || key === owner) continue
      const v = minChrome((child as Identifier).__compat)
      if (v === null) continue
      const name = memberName(key)
      if (BROWSERS.some((b) => (minVersion((child as Identifier).__compat, b) ?? NEVER) < NEVER)) shipped.add(name)
      seen.set(name, Math.min(seen.get(name) ?? Infinity, v))
    }
  }
  for (const root of [api, builtins])
    for (const [owner, node] of Object.entries(root)) if (owner !== '__compat') visit(node as Identifier, owner)
  const intl = builtins.Intl as Identifier
  for (const [owner, node] of Object.entries(intl)) if (owner !== '__compat') visit(node as Identifier, owner)
  return new Map([...seen].filter(([name, v]) => v > TARGET_CHROME && shipped.has(name) && /[a-z][A-Z]/u.test(name)))
}
export const LATE_METHODS: ReadonlyMap<string, number> = lateMethods()

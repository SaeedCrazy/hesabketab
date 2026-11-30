/* eslint-disable hk/no-physical-direction -- جدول utilityهای فیزیکی خود قاعده است */
/**
 * استخراج توکن‌های کلاس Tailwind از یک رشته و تشخیص utilityهای فیزیکی (چپ/راست).
 * فقط utilityهای منطقی مجازند (۰۱ §۵-۲۳-۶، D-30): ms/me/ps/pe/start/end/text-start/text-end/…
 */

/** utility فیزیکی ← جایگزین منطقی */
const PHYSICAL_PREFIX: ReadonlyArray<readonly [string, string]> = [
  ['scroll-ml', 'scroll-ms'],
  ['scroll-mr', 'scroll-me'],
  ['scroll-pl', 'scroll-ps'],
  ['scroll-pr', 'scroll-pe'],
  ['rounded-tl', 'rounded-ss'],
  ['rounded-tr', 'rounded-se'],
  ['rounded-bl', 'rounded-es'],
  ['rounded-br', 'rounded-ee'],
  ['rounded-l', 'rounded-s'],
  ['rounded-r', 'rounded-e'],
  ['border-l', 'border-s'],
  ['border-r', 'border-e'],
  ['ml', 'ms'],
  ['mr', 'me'],
  ['pl', 'ps'],
  ['pr', 'pe'],
  ['left', 'start'],
  ['right', 'end'],
]

const PHYSICAL_EXACT: ReadonlyMap<string, string> = new Map([
  ['text-left', 'text-start'],
  ['text-right', 'text-end'],
  ['float-left', 'float-start'],
  ['float-right', 'float-end'],
  ['clear-left', 'clear-start'],
  ['clear-right', 'clear-end'],
  ['bg-left', 'bg-position-[inline-start]'],
  ['bg-right', 'bg-position-[inline-end]'],
  ['origin-left', 'origin-[inline-start]'],
  ['origin-right', 'origin-[inline-end]'],
])

/** حذف variantها (`hover:`، `md:`، `[&>*]:`)، `!` و منفی */
export function utilityOf(token: string): string {
  let depth = 0
  let cut = 0
  for (let i = 0; i < token.length; i++) {
    const ch = token[i]
    if (ch === '[' || ch === '(') depth++
    else if (ch === ']' || ch === ')') depth--
    else if (ch === ':' && depth === 0) cut = i + 1
  }
  let u = token.slice(cut)
  if (u.startsWith('!')) u = u.slice(1)
  if (u.endsWith('!')) u = u.slice(0, -1)
  if (u.startsWith('-')) u = u.slice(1)
  return u
}

export interface PhysicalHit {
  token: string
  suggestion: string
  /** `true` وقتی utility پسوند دارد (مثل `ml-2`)؛ واژهٔ تنها (`left`) فقط در قالب کلاس شمرده می‌شود */
  hasSuffix: boolean
}

export function physicalHit(token: string): PhysicalHit | null {
  const u = utilityOf(token)
  const exact = PHYSICAL_EXACT.get(u)
  if (exact) return { token, suggestion: exact, hasSuffix: true }
  for (const [prefix, logical] of PHYSICAL_PREFIX) {
    if (u === prefix) return { token, suggestion: logical, hasSuffix: false }
    if (u.startsWith(`${prefix}-`)) return { token, suggestion: logical + u.slice(prefix.length), hasSuffix: true }
  }
  return null
}

export function classTokens(value: string): string[] {
  return value.split(/\s+/u).filter((t) => t.length > 0)
}

/** آیا رشته شبیه فهرست کلاس است؟ (فقط نویسه‌های مجاز نام کلاس Tailwind) */
export function looksLikeClassList(value: string): boolean {
  return /^[\w\s:/.[\]()&>*!#%,=-]+$/u.test(value) && /[a-z]/u.test(value)
}

import { AMOUNT_MAX_SCALE, MoneyError, fromDec, type Amount, type AmountUnit } from './amount.ts'
import { decMul, parseDec, rescale, trimScale, type Dec } from './decimal.ts'

export interface ParseAmountOptions {
  /** واحدی که کاربر تایپ کرده است؛ خروجی همیشه به ریال (واحد پایه) است */
  unit?: AmountUnit
  /** minor_unit ارز پایه (`ref.currency`؛ ریال ۰) */
  minorUnit?: number
  /** ضریب ریال جدید از بستهٔ قواعد؛ برای IRR_NEW اجباری */
  irrNewFactor?: string
}

const BIDI = /[\u{200E}\u{200F}\u{202A}-\u{202E}\u{2066}-\u{2069}\u{061C}]/gu
const GROUPING = /[,\u{066C}\u{060C}\u{2019}'_ \u{00A0}\u{202F}\u{2009}]/gu
const MINUS = /^[-\u{2212}\u{2010}\u{2011}\u{2013}]/u
const TRAILING_MINUS = /[-\u{2212}]$/u

function latinDigits(s: string): string {
  return s.replace(/[\u{06F0}-\u{06F9}\u{0660}-\u{0669}]/gu, (ch) => {
    const cp = ch.codePointAt(0) ?? 0
    return String(cp >= 0x06f0 ? cp - 0x06f0 : cp - 0x0660)
  })
}

/**
 * ورودی کاربر را به Amount ریالی تبدیل می‌کند (۰۱ §۵-۲۳-۸ و HkAmountInput):
 * هر سه نوع رقم، جداکنندهٔ هزارگان (`٬`، `,`، فاصله)، اعشار `٫` یا `.`، منفی با `-`، `−`، منهای پایانی یا پرانتز.
 * تومان دقیقاً ×۱۰ می‌شود. دقت بیشتر از minor_unit **رد** می‌شود (MoneyError('precision'))، نه گرد.
 */
export function parseAmount(input: string, options: ParseAmountOptions = {}): Amount {
  const { unit = 'IRR', minorUnit = 0 } = options
  if (!Number.isInteger(minorUnit) || minorUnit < 0 || minorUnit > AMOUNT_MAX_SCALE) {
    throw new MoneyError('precision', `minor_unit must be 0..4: ${String(minorUnit)}`)
  }
  let s = latinDigits(input.normalize('NFKC')).replace(BIDI, '').trim()
  let negative = false
  const paren = /^\((.*)\)$/u.exec(s)
  if (paren) {
    negative = true
    s = (paren[1] ?? '').trim()
  }
  if (MINUS.test(s)) {
    negative = !negative
    s = s.slice(1).trim()
  } else if (TRAILING_MINUS.test(s)) {
    negative = !negative
    s = s.slice(0, -1).trim()
  }
  s = s.replace(GROUPING, '').replace('\u{066B}', '.')
  if (!/^\d+(?:\.\d+)?$/u.test(s)) throw new MoneyError('invalid', `not an amount: ${JSON.stringify(input)}`)
  const parsed = parseDec(s)
  if (!parsed) throw new MoneyError('invalid', `not an amount: ${JSON.stringify(input)}`)
  let value: Dec = negative ? { n: -parsed.n, s: parsed.s } : parsed
  if (unit === 'IRT') value = decMul(value, { n: 10n, s: 0 })
  else if (unit === 'IRR_NEW') {
    const f = options.irrNewFactor ? parseDec(options.irrNewFactor) : null
    if (!f || f.n <= 0n) throw new MoneyError('unit', 'IRR_NEW needs an explicit positive redenomination factor')
    value = decMul(value, f)
  }
  const exact = trimScale(value)
  if (exact.s > minorUnit) {
    throw new MoneyError(
      'precision',
      `${JSON.stringify(input)} has more precision than minor_unit ${String(minorUnit)}`,
    )
  }
  return fromDec(rescale(exact, minorUnit, 'truncate'))
}

/** مانند parseAmount، ولی بی استثنا */
export function tryParseAmount(input: string, options: ParseAmountOptions = {}): Amount | null {
  try {
    return parseAmount(input, options)
  } catch (e) {
    if (e instanceof MoneyError) return null
    throw e
  }
}

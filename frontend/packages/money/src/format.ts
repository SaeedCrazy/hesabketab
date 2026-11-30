import { convertUnit, dec, isNegative, type Amount } from './amount.ts'
import { decToString, rescale, trimScale } from './decimal.ts'

const FA_DIGITS = '۰۱۲۳۴۵۶۷۸۹'
/** جداکنندهٔ هزارگان عربی U+066C و اعشار عربی U+066B (۰۱ §۵-۲۳-۸) */
export const FA_GROUP_SEPARATOR = '\u{066C}'
export const FA_DECIMAL_SEPARATOR = '\u{066B}'
/** علامت منهای ریاضی U+2212 برای نمایش با ارقام فارسی */
export const FA_MINUS = '\u{2212}'

export interface FormatAmountOptions {
  /** واحد نمایش؛ تومان دقیق است (IRR / 10) و بی‌صدا گرد نمی‌شود */
  displayUnit?: 'IRR' | 'IRT'
  digits?: 'fa' | 'latin'
  /** گزارش‌های حسابداری منفی را در پرانتز نشان می‌دهند */
  negative?: 'minus' | 'parens'
  /** کمینهٔ رقم اعشار (مثلاً minor_unit ارز)؛ پیش‌فرض: همان مقیاس مقدار */
  minFractionDigits?: number
  /** برچسب واحد از داده می‌آید، نه از کد (۰۱ §۵-۲۳-۸)؛ بی برچسب فقط عدد برمی‌گردد */
  unitLabel?: string
  grouping?: boolean
}

function group(int: string, sep: string): string {
  let out = ''
  for (let i = 0; i < int.length; i++) {
    if (i > 0 && (int.length - i) % 3 === 0) out += sep
    out += int.charAt(i)
  }
  return out
}

/** `formatAmount(a, {displayUnit, digits, negative})` (۰۱ §۵-۲۳-۸) */
export function formatAmount(a: Amount, options: FormatAmountOptions = {}): string {
  const { displayUnit = 'IRR', digits = 'fa', negative = 'minus', minFractionDigits = 0, grouping = true } = options
  const value = displayUnit === 'IRT' ? convertUnit(a, 'IRR', 'IRT') : a
  let d = dec(value)
  if (displayUnit === 'IRT') d = trimScale(d, minFractionDigits)
  if (d.s < minFractionDigits) d = rescale(d, minFractionDigits, 'truncate')
  const text = decToString({ n: d.n < 0n ? -d.n : d.n, s: d.s })
  const [int = '0', frac] = text.split('.')
  const fa = digits === 'fa'
  let body = grouping ? group(int, fa ? FA_GROUP_SEPARATOR : ',') : int
  if (frac !== undefined) body += (fa ? FA_DECIMAL_SEPARATOR : '.') + frac
  if (fa) body = body.replace(/[0-9]/gu, (x) => FA_DIGITS.charAt(Number(x)))
  if (isNegative(a)) body = negative === 'parens' ? `(${body})` : `${fa ? FA_MINUS : '-'}${body}`
  return options.unitLabel ? `${body} ${options.unitLabel}` : body
}

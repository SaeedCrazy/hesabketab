import {
  decAdd,
  decCmp,
  decMul,
  decSub,
  decToString,
  parseDec,
  rescale,
  type Dec,
  type RoundingMode,
} from './decimal.ts'

/**
 * مبلغ: رشتهٔ دهدهی برنددار (۰۱ §۵-۲۳-۸، D-29). قرارداد JSON: `^-?\d{1,20}(\.\d{1,4})?$` (دامنهٔ
 * `core.amount` = numeric(24,4)). حساب فقط با توابع همین بسته؛ قاعدهٔ `hk/no-amount-arithmetic` عملگرها را رد می‌کند.
 */
export type Amount = string & { readonly __brand: 'Amount' }

/** واحد ورود و نمایش مبلغ (`core.amount_unit`) */
export type AmountUnit = 'IRR' | 'IRT' | 'IRR_NEW'

export type { RoundingMode }

export const AMOUNT_PATTERN = /^-?\d{1,20}(?:\.\d{1,4})?$/u
export const AMOUNT_MAX_SCALE = 4

export type MoneyErrorCode = 'invalid' | 'precision' | 'overflow' | 'unit' | 'weights'

export class MoneyError extends Error {
  readonly code: MoneyErrorCode
  constructor(code: MoneyErrorCode, message: string) {
    super(message)
    this.name = 'MoneyError'
    this.code = code
  }
}

export function isAmount(value: unknown): value is Amount {
  return typeof value === 'string' && AMOUNT_PATTERN.test(value) && value !== '-0' && !/^-0(?:\.0+)?$/u.test(value)
}

/** رشتهٔ قرارداد API را به Amount تبدیل می‌کند (صفر منفی به صفر)؛ نادرست ⇒ MoneyError */
export function toAmount(value: string): Amount {
  if (!AMOUNT_PATTERN.test(value)) throw new MoneyError('invalid', `not a contract amount: ${JSON.stringify(value)}`)
  const d = parseDec(value)
  if (!d) throw new MoneyError('invalid', `not a decimal: ${value}`)
  return fromDec(d)
}

export function dec(a: Amount): Dec {
  const d = parseDec(a)
  if (!d) throw new MoneyError('invalid', `not an Amount: ${a}`)
  return d
}

export function fromDec(d: Dec): Amount {
  const text = decToString(d)
  const intDigits = text.replace(/^-/u, '').split('.')[0]?.length ?? 0
  if (intDigits > 20) throw new MoneyError('overflow', `more than 20 integer digits: ${text}`)
  if (d.s > AMOUNT_MAX_SCALE) throw new MoneyError('precision', `more than ${AMOUNT_MAX_SCALE} decimals: ${text}`)
  return text as Amount
}

export const ZERO = '0' as Amount

export function add(a: Amount, b: Amount): Amount {
  return fromDec(decAdd(dec(a), dec(b)))
}

export function sub(a: Amount, b: Amount): Amount {
  return fromDec(decSub(dec(a), dec(b)))
}

export function neg(a: Amount): Amount {
  const d = dec(a)
  return fromDec({ n: -d.n, s: d.s })
}

export function abs(a: Amount): Amount {
  const d = dec(a)
  return fromDec({ n: d.n < 0n ? -d.n : d.n, s: d.s })
}

export function sum(items: readonly Amount[]): Amount {
  return items.reduce<Amount>((acc, x) => add(acc, x), ZERO)
}

export function compare(a: Amount, b: Amount): -1 | 0 | 1 {
  return decCmp(dec(a), dec(b))
}

/** برابری عددی (۱۰ و 10.00 برابرند؛ `===` رشته‌ای نیستند) */
export function equals(a: Amount, b: Amount): boolean {
  return compare(a, b) === 0
}

export function isZero(a: Amount): boolean {
  return dec(a).n === 0n
}

export function isNegative(a: Amount): boolean {
  return dec(a).n < 0n
}

function checkMinor(minorUnit: number): void {
  if (!Number.isInteger(minorUnit) || minorUnit < 0 || minorUnit > AMOUNT_MAX_SCALE) {
    throw new MoneyError('precision', `minor_unit must be 0..4: ${String(minorUnit)}`)
  }
}

/** گرد کردن به `minor_unit` ارز (`ref.currency.minor_unit`)؛ پیش‌فرض نیمه رو به بیرون مثل `round()` در PostgreSQL */
export function roundPerCurrency(a: Amount, minorUnit: number, mode: RoundingMode = 'half_up'): Amount {
  checkMinor(minorUnit)
  return fromDec(rescale(dec(a), minorUnit, mode))
}

/** قطع به سمت صفر (`trunc()` در PostgreSQL)؛ فقط وقتی قاعدهٔ ماژول صریحاً بخواهد، مثل مالیات */
export function truncate(a: Amount, minorUnit: number): Amount {
  return roundPerCurrency(a, minorUnit, 'truncate')
}

/**
 * ضرب در نرخ یا مقدار دهدهی (رشته؛ مثل `core.rate` یا `core.qty`) و گرد کردن به minor_unit.
 * نتیجهٔ میانی دقیق است و فقط یک بار گرد می‌شود.
 */
export function mul(a: Amount, factor: string, minorUnit: number, mode: RoundingMode = 'half_up'): Amount {
  checkMinor(minorUnit)
  const f = parseDec(factor)
  if (!f) throw new MoneyError('invalid', `not a decimal factor: ${factor}`)
  return fromDec(rescale(decMul(dec(a), f), minorUnit, mode))
}

/**
 * تسهیم مبلغ به نسبت وزن‌ها با روش «بیشترین باقیمانده»: جمع سهم‌ها دقیقاً برابر کل است.
 * سهم‌ها در minor_unit قطع می‌شوند و واحدهای باقیمانده به بزرگ‌ترین باقیمانده‌ها (هم‌وزن: اندیس کمتر) می‌رسد.
 */
export function allocate(total: Amount, weights: readonly string[], minorUnit: number): Amount[] {
  checkMinor(minorUnit)
  const t = dec(total)
  if (t.s > minorUnit)
    throw new MoneyError('precision', `total ${total} has more decimals than minor_unit ${String(minorUnit)}`)
  const ws = weights.map((w) => {
    const d = parseDec(w)
    if (!d || d.n < 0n) throw new MoneyError('weights', `weight must be a non-negative decimal: ${w}`)
    return d
  })
  if (ws.length === 0) throw new MoneyError('weights', 'no weights')
  const ws0 = Math.max(...ws.map((w) => w.s))
  const wn = ws.map((w) => w.n * 10n ** BigInt(ws0 - w.s))
  const wsum = wn.reduce((x, y) => x + y, 0n)
  if (wsum === 0n) throw new MoneyError('weights', 'weights sum to zero')
  const units = t.n * 10n ** BigInt(minorUnit - t.s) // کل به واحد کوچک
  const sign = units < 0n ? -1n : 1n
  const absUnits = units < 0n ? -units : units
  const base = wn.map((w) => (absUnits * w) / wsum)
  const rem = wn.map((w, i) => ({ i, r: (absUnits * w) % wsum, base: base[i] ?? 0n }))
  let left = absUnits - base.reduce((x, y) => x + y, 0n)
  rem.sort((x, y) => (x.r === y.r ? x.i - y.i : x.r > y.r ? -1 : 1))
  const out = [...base]
  for (const { i } of rem) {
    if (left === 0n) break
    out[i] = (out[i] ?? 0n) + 1n
    left -= 1n
  }
  return out.map((u) => fromDec({ n: sign * u, s: minorUnit }))
}

/**
 * ریال به تومان و برعکس (IRT = IRR / 10، دقیق)، و ریال جدید با ضریب صریح (`currency.redenomination.factor` از
 * بستهٔ قواعد؛ پیش‌فرضی در کد نیست). خروجی کوتاه‌ترین نمایش دقیق است و هرگز بی‌صدا گرد نمی‌شود: اگر نتیجه بیش از
 * ۴ رقم اعشار لازم داشته باشد MoneyError('precision').
 */
export function convertUnit(a: Amount, from: AmountUnit, to: AmountUnit, opts: { irrNewFactor?: string } = {}): Amount {
  if (from === to) return a
  const factor = (): Dec => {
    const f = opts.irrNewFactor ? parseDec(opts.irrNewFactor) : null
    if (!f || f.n <= 0n) throw new MoneyError('unit', 'IRR_NEW needs an explicit positive redenomination factor')
    return f
  }
  const perIrr = (unit: AmountUnit): Dec =>
    unit === 'IRR' ? { n: 1n, s: 0 } : unit === 'IRT' ? { n: 10n, s: 0 } : factor()
  // مقدار به ریال = a × perIrr(from)؛ مقدار مقصد = ریال ÷ perIrr(to)
  const irr = decMul(dec(a), perIrr(from))
  const den = perIrr(to)
  for (let s = 0; s <= AMOUNT_MAX_SCALE; s++) {
    const e = s + den.s - irr.s
    const num = e >= 0 ? irr.n * 10n ** BigInt(e) : irr.n
    const d = e >= 0 ? den.n : den.n * 10n ** BigInt(-e)
    if (num % d === 0n) return fromDec({ n: num / d, s })
  }
  throw new MoneyError('precision', `${a} ${from} is not exactly representable in ${to}`)
}

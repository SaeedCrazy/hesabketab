/**
 * عدد دهدهی دقیق روی BigInt (درونی؛ بیرون از این بسته دیده نمی‌شود): مقدار = n / 10^s.
 * هیچ مسیر `number` یا ممیز شناوری برای مبلغ نیست (D-29). مقیاس مثل `numeric` در PostgreSQL حفظ می‌شود،
 * پس خروجی‌ها با SQL و `Decimal` پایتون بایت‌به‌بایت برابرند (مثلاً trunc(16.6, 2) ← «16.60»).
 */

export interface Dec {
  readonly n: bigint
  readonly s: number
}

export type RoundingMode = 'half_up' | 'half_even' | 'truncate' | 'floor' | 'ceil'

const DEC_RE = /^(-?)(\d+)(?:\.(\d+))?$/u

const pow10 = (k: number): bigint => 10n ** BigInt(k)

export function parseDec(text: string): Dec | null {
  const m = DEC_RE.exec(text)
  if (!m) return null
  const frac = m[3] ?? ''
  const n = BigInt(`${m[2] ?? '0'}${frac}`)
  return { n: m[1] === '-' ? -n : n, s: frac.length }
}

export function decToString(d: Dec): string {
  const neg = d.n < 0n
  const abs = (neg ? -d.n : d.n).toString().padStart(d.s + 1, '0')
  const int = abs.slice(0, abs.length - d.s)
  const frac = abs.slice(abs.length - d.s)
  const body = d.s > 0 ? `${int}.${frac}` : int
  return neg && d.n !== 0n ? `-${body}` : body
}

export function align(a: Dec, b: Dec): [bigint, bigint, number] {
  const s = Math.max(a.s, b.s)
  return [a.n * pow10(s - a.s), b.n * pow10(s - b.s), s]
}

export const decAdd = (a: Dec, b: Dec): Dec => {
  const [x, y, s] = align(a, b)
  return { n: x + y, s }
}
export const decSub = (a: Dec, b: Dec): Dec => {
  const [x, y, s] = align(a, b)
  return { n: x - y, s }
}
export const decMul = (a: Dec, b: Dec): Dec => ({ n: a.n * b.n, s: a.s + b.s })
export const decCmp = (a: Dec, b: Dec): -1 | 0 | 1 => {
  const [x, y] = align(a, b)
  return x < y ? -1 : x > y ? 1 : 0
}

/** تقسیم صحیح num/den با گرد کردن طبق حالت (den > 0 یا < 0) */
export function divRound(num: bigint, den: bigint, mode: RoundingMode): bigint {
  if (den === 0n) throw new RangeError('division by zero')
  if (den < 0n) return divRound(-num, -den, mode)
  const q = num / den // به سمت صفر
  const r = num % den
  if (r === 0n) return q
  const sign = num < 0n ? -1n : 1n
  switch (mode) {
    case 'truncate':
      return q
    case 'floor':
      return sign < 0n ? q - 1n : q
    case 'ceil':
      return sign > 0n ? q + 1n : q
    case 'half_up': {
      const twice = 2n * (r < 0n ? -r : r)
      return twice >= den ? q + sign : q
    }
    case 'half_even': {
      const twice = 2n * (r < 0n ? -r : r)
      if (twice > den) return q + sign
      if (twice < den) return q
      return q % 2n === 0n ? q : q + sign
    }
  }
}

/** تغییر مقیاس به s با گرد کردن (افزایش مقیاس همیشه دقیق است) */
export function rescale(d: Dec, s: number, mode: RoundingMode): Dec {
  if (s >= d.s) return { n: d.n * pow10(s - d.s), s }
  return { n: divRound(d.n, pow10(d.s - s), mode), s }
}

/** a / b با مقیاس خروجی s */
export function decDiv(a: Dec, b: Dec, s: number, mode: RoundingMode): Dec {
  // a.n/10^a.s ÷ b.n/10^b.s = (a.n * 10^(s + b.s - a.s)) / b.n   (به مقیاس s)
  const shift = s + b.s - a.s
  const num = shift >= 0 ? a.n * pow10(shift) : a.n
  const den = shift >= 0 ? b.n : b.n * pow10(-shift)
  return { n: divRound(num, den, mode), s }
}

/** حذف صفرهای انتهایی اعشار تا کمینهٔ minScale */
export function trimScale(d: Dec, minScale = 0): Dec {
  let { n, s } = d
  while (s > minScale && n % 10n === 0n) {
    n /= 10n
    s -= 1
  }
  return { n, s }
}

import { dec, type Amount } from './amount.ts'

const ONES = ['', 'یک', 'دو', 'سه', 'چهار', 'پنج', 'شش', 'هفت', 'هشت', 'نه']
const TEENS = ['ده', 'یازده', 'دوازده', 'سیزده', 'چهارده', 'پانزده', 'شانزده', 'هفده', 'هجده', 'نوزده']
const TENS = ['', '', 'بیست', 'سی', 'چهل', 'پنجاه', 'شصت', 'هفتاد', 'هشتاد', 'نود']
const HUNDREDS = ['', 'یکصد', 'دویست', 'سیصد', 'چهارصد', 'پانصد', 'ششصد', 'هفتصد', 'هشتصد', 'نهصد']
const SCALES = ['', 'هزار', 'میلیون', 'میلیارد', 'هزار میلیارد', 'میلیون میلیارد', 'میلیارد میلیارد']
const FRACTION_NAMES = ['', 'دهم', 'صدم', 'هزارم', 'ده‌هزارم']
const AND = ' و '

function under1000(n: number): string {
  const parts: string[] = []
  const h = Math.floor(n / 100)
  const rest = n % 100
  if (h > 0) parts.push(HUNDREDS[h] ?? '')
  if (rest >= 10 && rest < 20) parts.push(TEENS[rest - 10] ?? '')
  else {
    const t = Math.floor(rest / 10)
    const o = rest % 10
    if (t > 0) parts.push(TENS[t] ?? '')
    if (o > 0) parts.push(ONES[o] ?? '')
  }
  return parts.join(AND)
}

/** عدد صحیح نامنفی (BigInt) به حروف فارسی: سه‌رقمی‌ها با «و» به هم می‌پیوندند */
export function integerToWordsFa(value: bigint): string {
  if (value < 0n) return `منفی ${integerToWordsFa(-value)}`
  if (value === 0n) return 'صفر'
  const groups: number[] = []
  let v = value
  while (v > 0n) {
    groups.push(Number(v % 1000n))
    v /= 1000n
  }
  if (groups.length > SCALES.length) throw new RangeError('number too large for Persian words')
  const parts: string[] = []
  for (let i = groups.length - 1; i >= 0; i--) {
    const g = groups[i] ?? 0
    if (g === 0) continue
    const scale = SCALES[i] ?? ''
    parts.push(scale ? `${under1000(g)} ${scale}` : under1000(g))
  }
  return parts.join(AND)
}

/**
 * مبلغ به حروف (۰۱ §۵-۲۳-۸): `amountToWordsFa('12500000', 'ریال')` ← «دوازده میلیون و پانصد هزار ریال».
 * برچسب واحد از داده می‌آید. بخش اعشاری با «ممیز» و نام مرتبه (دهم، صدم، …) خوانده می‌شود.
 */
export function amountToWordsFa(a: Amount, unitLabel?: string): string {
  const d = dec(a)
  const negative = d.n < 0n
  const abs = negative ? -d.n : d.n
  const scale = 10n ** BigInt(d.s)
  const int = abs / scale
  const frac = abs % scale
  let words = integerToWordsFa(int)
  if (frac !== 0n) {
    let fs = d.s
    let f = frac
    while (f % 10n === 0n) {
      f /= 10n
      fs -= 1
    }
    words += ` ممیز ${integerToWordsFa(f)} ${FRACTION_NAMES[fs] ?? ''}`
  }
  if (negative) words = `منفی ${words}`
  return unitLabel ? `${words} ${unitLabel}` : words
}

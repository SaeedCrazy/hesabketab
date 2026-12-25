/**
 * تقویم جلالی (D-30، ۰۱ §۵-۲۳-۶): نمایش و ورود جلالی؛ API و ذخیره فقط `YYYY-MM-DD` میلادی. هفته از شنبه است.
 *
 * تبدیل با الگوریتم محاسباتی Borkowski (همان الگوریتم jalaali-js و هم‌رأی با همتای پایتونی jdatetime) پیاده شده
 * است، نه با jalaliday: آزمون برابری هر روز ۱۳۰۰ تا ۱۴۹۹ نشان داد jalaliday 3.1.1 تبدیل میلادی به جلالیِ
 * ژانویه و فوریهٔ سال‌های کبیسهٔ میلادی را یک روز جابه‌جا می‌کند (۲٬۹۴۰ روز از ۷۳٬۰۴۹؛ ADR 0007).
 */
import { toLatinDigits, toPersianDigits } from '@hk/text'

export interface JalaliDate {
  /** سال جلالی */
  jy: number
  /** ماه ۱ تا ۱۲ */
  jm: number
  /** روز ۱ تا ۳۱ */
  jd: number
}

/** تاریخ میلادی تقویمی (بی ساعت و منطقهٔ زمانی) به قالب API */
export type IsoDate = string & { readonly __brand: 'IsoDate' }

const ISO_RE = /^(\d{4})-(\d{2})-(\d{2})$/u

export const JALALI_MONTHS_FA = [
  'فروردین',
  'اردیبهشت',
  'خرداد',
  'تیر',
  'مرداد',
  'شهریور',
  'مهر',
  'آبان',
  'آذر',
  'دی',
  'بهمن',
  'اسفند',
] as const

/** نام روزهای هفته از شنبه (هفتهٔ ایرانی) */
export const WEEKDAYS_FA = ['شنبه', 'یکشنبه', 'دوشنبه', 'سه‌شنبه', 'چهارشنبه', 'پنجشنبه', 'جمعه'] as const

export function isIsoDate(value: string): value is IsoDate {
  const m = ISO_RE.exec(value)
  if (!m) return false
  const y = Number(m[1])
  const mo = Number(m[2])
  const d = Number(m[3])
  const dt = new Date(Date.UTC(y, mo - 1, d))
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === mo - 1 && dt.getUTCDate() === d
}

// ---------------------------------------------------------------- الگوریتم (Borkowski؛ معتبر برای سال -61 تا 3177)
const div = (a: number, b: number): number => Math.trunc(a / b)
const mod = (a: number, b: number): number => a - Math.trunc(a / b) * b

const BREAKS = [
  -61, 9, 38, 199, 426, 686, 756, 818, 1111, 1181, 1210, 1635, 2060, 2097, 2192, 2262, 2324, 2394, 2456, 3178,
]

interface JalCal {
  /** ۰ یعنی کبیسه؛ ۱ تا ۴ فاصله از کبیسهٔ پیشین */
  leap: number
  gy: number
  /** روز مارس میلادی که ۱ فروردین در آن است */
  march: number
}

function jalCal(jy: number): JalCal {
  const gy = jy + 621
  let leapJ = -14
  let jp = BREAKS[0] ?? -61
  if (jy < jp || jy >= (BREAKS[BREAKS.length - 1] ?? 3178))
    throw new RangeError(`Jalali year out of range: ${String(jy)}`)
  let jump = 0
  for (let i = 1; i < BREAKS.length; i++) {
    const jm = BREAKS[i] ?? 0
    jump = jm - jp
    if (jy < jm) break
    leapJ += div(jump, 33) * 8 + div(mod(jump, 33), 4)
    jp = jm
  }
  let n = jy - jp
  leapJ += div(n, 33) * 8 + div(mod(n, 33) + 3, 4)
  if (mod(jump, 33) === 4 && jump - n === 4) leapJ += 1
  const leapG = div(gy, 4) - div((div(gy, 100) + 1) * 3, 4) - 150
  const march = 20 + leapJ - leapG
  if (jump - n < 6) n = n - jump + div(jump + 4, 33) * 33
  let leap = mod(mod(n + 1, 33) - 1, 4)
  if (leap === -1) leap = 4
  return { leap, gy, march }
}

/** میلادی به شمارهٔ روز ژولینی */
function g2d(gy: number, gm: number, gd: number): number {
  const d = div((gy + div(gm - 8, 6) + 100100) * 1461, 4) + div(153 * mod(gm + 9, 12) + 2, 5) + gd - 34840408
  return d - div(div(gy + 100100 + div(gm - 8, 6), 100) * 3, 4) + 752
}

/** شمارهٔ روز ژولینی به میلادی */
function d2g(jdn: number): [number, number, number] {
  let j = 4 * jdn + 139361631
  j += div(div(4 * jdn + 183187720, 146097) * 3, 4) * 4 - 3908
  const i = div(mod(j, 1461), 4) * 5 + 308
  const gd = div(mod(i, 153), 5) + 1
  const gm = mod(div(i, 153), 12) + 1
  const gy = div(j, 1461) - 100100 + div(8 - gm, 6)
  return [gy, gm, gd]
}

function j2d(jy: number, jm: number, jd: number): number {
  const r = jalCal(jy)
  return g2d(r.gy, 3, r.march) + (jm - 1) * 31 - div(jm, 7) * (jm - 7) + jd - 1
}

function d2j(jdn: number): JalaliDate {
  const [gy] = d2g(jdn)
  let jy = gy - 621
  const r = jalCal(jy)
  let k = jdn - g2d(gy, 3, r.march)
  if (k >= 0) {
    if (k <= 185) return { jy, jm: 1 + div(k, 31), jd: mod(k, 31) + 1 }
    k -= 186
  } else {
    jy -= 1
    k += 179
    if (r.leap === 1) k += 1
  }
  return { jy, jm: 7 + div(k, 30), jd: mod(k, 30) + 1 }
}

function isoParts(iso: string): [number, number, number] {
  if (!isIsoDate(iso)) throw new RangeError(`not an ISO calendar date: ${iso}`)
  return [Number(iso.slice(0, 4)), Number(iso.slice(5, 7)), Number(iso.slice(8, 10))]
}

const pad = (n: number, w: number): string => String(n).padStart(w, '0')

// ---------------------------------------------------------------- API

export function toJalali(iso: string): JalaliDate {
  const [y, m, d] = isoParts(iso)
  return d2j(g2d(y, m, d))
}

export function isJalaliLeapYear(jy: number): boolean {
  return jalCal(jy).leap === 0
}

/** طول ماه جلالی: ۶ ماه اول ۳۱، ۵ ماه بعد ۳۰، اسفند ۲۹ یا ۳۰ */
export function jalaliMonthLength(jy: number, jm: number): number {
  if (jm < 1 || jm > 12) throw new RangeError(`month out of range: ${String(jm)}`)
  if (jm <= 6) return 31
  if (jm <= 11) return 30
  return isJalaliLeapYear(jy) ? 30 : 29
}

export function isValidJalali(d: JalaliDate): boolean {
  return (
    Number.isInteger(d.jy) &&
    Number.isInteger(d.jm) &&
    Number.isInteger(d.jd) &&
    d.jy >= 1 &&
    d.jy <= 3177 &&
    d.jm >= 1 &&
    d.jm <= 12 &&
    d.jd >= 1 &&
    d.jd <= jalaliMonthLength(d.jy, d.jm)
  )
}

export function fromJalali(d: JalaliDate): IsoDate {
  if (!isValidJalali(d)) throw new RangeError(`invalid Jalali date: ${JSON.stringify(d)}`)
  const [gy, gm, gd] = d2g(j2d(d.jy, d.jm, d.jd))
  return `${pad(gy, 4)}-${pad(gm, 2)}-${pad(gd, 2)}` as IsoDate
}

/** شمارهٔ روز هفته با شنبه = ۰ */
export function weekdayIndex(iso: string): number {
  const [y, m, d] = isoParts(iso)
  return (new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 1) % 7
}

export interface FormatJalaliOptions {
  digits?: 'fa' | 'latin'
}

const TOKENS = /\[[^\]]*\]|YYYY|YY|MMMM|MM|M|DD|D|dddd/gu

/**
 * قالب‌بندی جلالی: `YYYY`، `YY`، `MMMM` (نام ماه)، `MM`، `M`، `DD`، `D`، `dddd` (نام روز هفته) و متن ثابت در `[…]`.
 */
export function formatJalali(iso: string, pattern = 'YYYY/MM/DD', options: FormatJalaliOptions = {}): string {
  const { jy, jm, jd } = toJalali(iso)
  const text = pattern.replace(TOKENS, (t) => {
    switch (t) {
      case 'YYYY':
        return pad(jy, 4)
      case 'YY':
        return pad(jy % 100, 2)
      case 'MMMM':
        return JALALI_MONTHS_FA[jm - 1] ?? ''
      case 'MM':
        return pad(jm, 2)
      case 'M':
        return String(jm)
      case 'DD':
        return pad(jd, 2)
      case 'D':
        return String(jd)
      case 'dddd':
        return WEEKDAYS_FA[weekdayIndex(iso)] ?? ''
      default:
        return t.slice(1, -1)
    }
  })
  return options.digits === 'latin' ? toLatinDigits(text) : toPersianDigits(text)
}

/** سال‌هایی که کسی در فرم می‌نویسد. بیرون از آن تقریباً همیشه سال میلادی است: ۲۰۲۷ جلالی یعنی ۶۲۲ سال بعد. */
const INPUT_YEARS = { first: 1300, last: 1499 } as const
const GREGORIAN_YEARS = { first: 1900, last: 2100 } as const

function inputParts(value: string): [number, number, number] | null {
  const m = /^(\d{4})(?:([/\-.])(\d{1,2})[/\-.](\d{1,2})|(\d{2})(\d{2}))$/u.exec(toLatinDigits(value).trim())
  return m ? [Number(m[1]), Number(m[3] ?? m[5]), Number(m[4] ?? m[6])] : null
}

/**
 * ورودی آزاد کاربر (`۱۴۰۵/۸/۲۶`، `1405-08-26`، `١٤٠٥.٠٨.٢٦`، هشت رقم پیوستهٔ `14050826`) به ISO میلادی؛ نامعتبر ⇒ null.
 * هر سه نوع رقم و جداکنندهٔ `/`، `-` و `.` پذیرفته می‌شوند (۰۱ §۵-۲۳-۲). روز بیرون از طول ماه و سال بیرون از ۱۳۰۰ تا ۱۴۹۹ رد
 * می‌شود (گرد نمی‌شود).
 */
export function parseJalaliInput(value: string): IsoDate | null {
  const parts = inputParts(value)
  if (!parts) return null
  const [jy, jm, jd] = parts
  if (jy < INPUT_YEARS.first || jy > INPUT_YEARS.last) return null
  const d = { jy, jm, jd }
  return isValidJalali(d) ? fromJalali(d) : null
}

export type JalaliInputProblem =
  | { readonly reason: 'date' }
  /** تاریخ کامل با سالی که شمسی نیست؛ `gregorian` همان روز است اگر میلادی خوانده شود */
  | { readonly reason: 'year'; readonly gregorian: IsoDate | null }

/** چرا `parseJalaliInput` این متن را نپذیرفت. تاریخ میلادی بی‌صدا تبدیل نمی‌شود، فقط به کاربر گفته می‌شود. */
export function jalaliInputProblem(value: string): JalaliInputProblem {
  const parts = inputParts(value)
  if (!parts || (parts[0] >= INPUT_YEARS.first && parts[0] <= INPUT_YEARS.last)) return { reason: 'date' }
  const [y, m, d] = parts
  const iso = `${pad(y, 4)}-${pad(m, 2)}-${pad(d, 2)}`
  const gregorian = y >= GREGORIAN_YEARS.first && y <= GREGORIAN_YEARS.last && isIsoDate(iso)
  return { reason: 'year', gregorian: gregorian ? iso : null }
}

/** نمایش ورودی استاندارد `YYYY/MM/DD` با ارقام خواسته‌شده */
export function toJalaliInput(iso: string, digits: 'fa' | 'latin' = 'fa'): string {
  return formatJalali(iso, 'YYYY/MM/DD', { digits })
}

/** افزودن روز به تاریخ ISO (برای تقویم انتخاب تاریخ) */
export function addDays(iso: string, days: number): IsoDate {
  const [y, m, d] = isoParts(iso)
  const [gy, gm, gd] = d2g(g2d(y, m, d) + days)
  return `${pad(gy, 4)}-${pad(gm, 2)}-${pad(gd, 2)}` as IsoDate
}

export interface FiscalPeriod {
  /** سال مالی به نام سال جلالی آغازش */
  fiscalYear: number
  /** دورهٔ ماهانهٔ ۱ تا ۱۲ از آغاز سال مالی */
  period: number
}

/**
 * سال و دورهٔ مالی ماهانه برای سال مالی‌ای که از روز اول ماه جلالی `startMonth` آغاز می‌شود (پیش‌فرض فروردین).
 * مرز واقعی سال و دوره از سرور می‌آید (ledger)؛ این تابع فقط برای نمایش و پیش‌فرض فرم است.
 */
export function fiscalPeriodOf(iso: string, startMonth = 1): FiscalPeriod {
  if (!Number.isInteger(startMonth) || startMonth < 1 || startMonth > 12)
    throw new RangeError('startMonth must be 1..12')
  const { jy, jm } = toJalali(iso)
  const offset = (jm - startMonth + 12) % 12
  return { fiscalYear: jm >= startMonth ? jy : jy - 1, period: offset + 1 }
}

/** امروز در منطقهٔ زمانی تهران (Asia/Tehran؛ بی ساعت تابستانی از ۱۴۰۲) به ISO */
export function todayIso(now: Date = new Date()): IsoDate {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Tehran',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(now)
  return parts as IsoDate
}

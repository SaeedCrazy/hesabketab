/**
 * سال مالی آزمون‌ها همان سال شمسی امروز است، چون خود نصب هم با ساعت واقعی کار می‌کند: شرکتی که سال جاری را ندارد در صفحهٔ خانه
 * «آماده نیست». تقویم از `Intl` خود Node است، نه از `@hk/jalali` که برنامه با آن حساب می‌کند.
 */
export interface JalaliYear {
  readonly start_date: string
  readonly end_date: string
  /** همان دو روز، آن‌گونه که صفحه نشان می‌دهد: ۱۴۰۵/۰۱/۰۱ */
  readonly first: string
  readonly last: string
}

const DAY = 86_400_000
const TEHRAN = 3.5 * 3_600_000
const PERSIAN = new Intl.DateTimeFormat('fa-IR-u-ca-persian-nu-arabext', {
  timeZone: 'UTC',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
})

const shown = (day: number): string => {
  const part = Object.fromEntries(PERSIAN.formatToParts(day).map(({ type, value }) => [type, value]))
  return `${String(part['year'])}/${String(part['month'])}/${String(part['day'])}`
}
const iso = (day: number): string => new Date(day).toISOString().slice(0, 10)

/** نخستین روز سالی که این روز در آن است */
function newYear(day: number): number {
  let first = day
  while (!shown(first).endsWith('/۰۱/۰۱')) first -= DAY
  return first
}

/** سال شمسی امروز؛ `ahead` سال‌های پس از آن */
export function jalaliYear(ahead = 0, now: number = Date.now()): JalaliYear {
  let start = newYear(Math.floor((now + TEHRAN) / DAY) * DAY)
  for (let i = 0; i < ahead; i += 1) start = newYear(start + 370 * DAY)
  const end = newYear(start + 370 * DAY) - DAY
  return { start_date: iso(start), end_date: iso(end), first: shown(start), last: shown(end) }
}

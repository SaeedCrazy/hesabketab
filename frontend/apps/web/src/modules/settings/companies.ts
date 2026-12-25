import type { components } from '@hk/api-client'
import { fromJalali, jalaliMonthLength, toJalali, todayIso, type IsoDate } from '@hk/jalali'

export type CompanyRow = components['schemas']['CompanyOut']
export type BranchRow = components['schemas']['BranchOut']

/** سال مالی پیشنهادی: سال شمسی جاری، از ۱ فروردین تا پایان اسفند */
export function currentJalaliYear(today: IsoDate = todayIso()): { start_date: IsoDate; end_date: IsoDate } {
  const { jy } = toJalali(today)
  return {
    start_date: fromJalali({ jy, jm: 1, jd: 1 }),
    end_date: fromJalali({ jy, jm: 12, jd: jalaliMonthLength(jy, 12) }),
  }
}

/** کد کوتاه بعدی: شمارهٔ یکی بیشتر از بزرگ‌ترین کد عددی */
export function nextCode(rows: readonly { readonly code: string }[]): string {
  const numbers = rows.map(({ code }) => (/^\d{1,9}$/u.test(code) ? Number(code) : 0))
  return String(Math.max(0, ...numbers) + 1)
}

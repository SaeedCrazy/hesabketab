import type { components } from '@hk/api-client'
import { addDays, fromJalali, jalaliMonthLength, toJalali, todayIso, type IsoDate } from '@hk/jalali'

export type YearSummary = components['schemas']['FiscalYearSummary']
export type Year = components['schemas']['FiscalYearOut']
export type Period = components['schemas']['FiscalPeriodOut']
export type PeriodStatus = Period['status']

export const PERIOD_TONE = { open: 'success', soft_closed: 'warning', closed: 'neutral', locked: 'danger' } as const
export const YEAR_TONE = { open: 'success', closing: 'warning', closed: 'neutral', locked: 'danger' } as const

export interface Step {
  /** نام متن و دکمهٔ این کار */
  readonly name: 'soft' | 'close' | 'reopen' | 'lock' | 'unlock'
  readonly to: PeriodStatus
  readonly permission: string
  readonly needsReason: boolean
}
const CLOSE = { permission: 'ledger.period.close', needsReason: false } as const
const REOPEN = { permission: 'ledger.period.reopen', needsReason: true } as const

/** کارهایی که از هر وضعیت می‌شود کرد (۰۳ §۵-۴)؛ سرور همین‌ها را می‌پذیرد و شرط‌های دیگر را خودش می‌سنجد. */
export const STEPS: Readonly<Record<PeriodStatus, readonly Step[]>> = {
  open: [
    { name: 'soft', to: 'soft_closed', ...CLOSE },
    { name: 'close', to: 'closed', ...CLOSE },
  ],
  soft_closed: [
    { name: 'close', to: 'closed', ...CLOSE },
    { name: 'reopen', to: 'open', ...REOPEN },
  ],
  closed: [
    { name: 'reopen', to: 'open', ...REOPEN },
    { name: 'lock', to: 'locked', permission: 'ledger.period.lock', needsReason: false },
  ],
  locked: [{ name: 'unlock', to: 'closed', permission: 'ledger.period.unlock', needsReason: true }],
}

/** سال مالی بعدی: از فردای آخرین سال تا یک سال شمسی کامل پس از آن. بی سال قبلی، سال شمسی جاری. */
export function proposeYear(
  years: readonly Pick<YearSummary, 'end_date'>[],
  today: IsoDate = todayIso(),
): { code: string; start: IsoDate; end: IsoDate } {
  const last = years
    .map(({ end_date: end }) => end as string)
    .sort()
    .at(-1)
  const start = last === undefined ? fromJalali({ jy: toJalali(today).jy, jm: 1, jd: 1 }) : addDays(last, 1)
  const { jy, jm, jd } = toJalali(start)
  const next = { jy: jy + 1, jm, jd: Math.min(jd, jalaliMonthLength(jy + 1, jm)) }
  return { code: String(jy), start, end: addDays(fromJalali(next), -1) }
}

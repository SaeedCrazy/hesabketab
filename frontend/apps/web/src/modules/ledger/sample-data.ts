import type { IsoDate } from '@hk/jalali'
import { ZERO, add, sub, toAmount, type Amount } from '@hk/money'

/**
 * دادهٔ نمونهٔ دفتر روزنامه برای اسکلت فاز ۰ (در فاز ۱ از `GET /api/v1/ledger/vouchers` با TanStack Query می‌آید).
 * مبلغ‌ها رشتهٔ دهدهی‌اند و مانده فقط با @hk/money حساب می‌شود (D-29). شرح‌ها داده‌اند، نه متن رابط.
 */
export type AccountKey = 'cash' | 'bank' | 'sales' | 'vat' | 'rent' | 'receivable'

export interface JournalLine {
  id: string
  voucher: number
  date: IsoDate
  account: AccountKey
  description: string
  debit: Amount
  credit: Amount
}

export interface JournalRow extends JournalLine {
  balance: Amount
}

const line = (
  id: string,
  voucher: number,
  date: string,
  account: AccountKey,
  description: string,
  debit: string,
  credit: string,
): JournalLine => ({
  id,
  voucher,
  date: date as IsoDate,
  account,
  description,
  debit: toAmount(debit),
  credit: toAmount(credit),
})

export const SAMPLE_LINES: readonly JournalLine[] = [
  line('1-1', 1401, '2026-11-01', 'cash', 'فروش نقدی کافه — شیفت صبح', '48500000', '0'),
  line('1-2', 1401, '2026-11-01', 'sales', 'فروش نقدی کافه — شیفت صبح', '0', '44090909'),
  line('1-3', 1401, '2026-11-01', 'vat', 'مالیات بر ارزش افزودهٔ فروش', '0', '4409091'),
  line('2-1', 1402, '2026-11-03', 'rent', 'اجارهٔ آبان ماه', '120000000', '0'),
  line('2-2', 1402, '2026-11-03', 'bank', 'پرداخت اجاره از بانک ملت', '0', '120000000'),
  line('3-1', 1403, '2026-11-10', 'receivable', 'فروش نسیه به مشتری عمده', '237500000', '0'),
  line('3-2', 1403, '2026-11-10', 'sales', 'فروش نسیه به مشتری عمده', '0', '215909091'),
  line('3-3', 1403, '2026-11-10', 'vat', 'مالیات بر ارزش افزودهٔ فروش نسیه', '0', '21590909'),
  line('4-1', 1404, '2026-11-17', 'bank', 'وصول بخشی از طلب مشتری', '95000000', '0'),
  line('4-2', 1404, '2026-11-17', 'receivable', 'وصول بخشی از طلب مشتری', '0', '95000000'),
]

/** مانده‌ی جاری = جمع (بدهکار − بستانکار) تا این سطر */
export function withRunningBalance(lines: readonly JournalLine[]): JournalRow[] {
  let balance = ZERO
  return lines.map((l) => {
    balance = add(balance, sub(l.debit, l.credit))
    return { ...l, balance }
  })
}

export function totals(lines: readonly JournalLine[]): { debit: Amount; credit: Amount } {
  return lines.reduce((acc, l) => ({ debit: add(acc.debit, l.debit), credit: add(acc.credit, l.credit) }), {
    debit: ZERO,
    credit: ZERO,
  })
}

/** بارگذاری ساختگی (تأخیر کوتاه تا حالت بارگذاری هم دیده و آزموده شود) */
export async function loadJournal(delayMs = 250): Promise<readonly JournalLine[]> {
  await new Promise((resolve) => setTimeout(resolve, delayMs))
  return SAMPLE_LINES
}

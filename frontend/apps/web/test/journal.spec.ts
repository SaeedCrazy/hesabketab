import { equals, isZero, toAmount } from '@hk/money'
import { faSearchKey } from '@hk/text'
import { describe, expect, it } from 'vitest'
import { SAMPLE_LINES, loadJournal, totals, withRunningBalance } from '../src/modules/ledger/sample-data.ts'

describe('sample journal (double entry with exact money)', () => {
  it('is balanced: total debit equals total credit and the running balance ends at zero', () => {
    const sum = totals(SAMPLE_LINES)
    expect(equals(sum.debit, sum.credit)).toBe(true)
    expect(sum.debit).toBe('501000000')
    const rows = withRunningBalance(SAMPLE_LINES)
    expect(isZero(rows[rows.length - 1]?.balance ?? toAmount('1'))).toBe(true)
  })
  it('every voucher is balanced on its own', () => {
    const byVoucher = new Map<number, typeof SAMPLE_LINES>()
    for (const l of SAMPLE_LINES) byVoucher.set(l.voucher, [...(byVoucher.get(l.voucher) ?? []), l])
    for (const lines of byVoucher.values()) {
      const s = totals(lines)
      expect(equals(s.debit, s.credit)).toBe(true)
    }
  })
  it('search keys match Arabic-keyboard input against Persian text', () => {
    const line = SAMPLE_LINES.find((l) => l.account === 'rent')
    expect(faSearchKey(line?.description ?? '')).toContain(faSearchKey('اجارهٔ'))
    expect(faSearchKey('فروش نسيه')).toBe(faSearchKey('فروش نسیه'))
  })
  it('loads asynchronously', async () => {
    expect(await loadJournal(0)).toBe(SAMPLE_LINES)
  })
})

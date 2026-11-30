import { describe, expect, it } from 'vitest'
import { FA_MINUS, formatAmount, toAmount } from '../src/index.ts'

const a = toAmount

describe('formatAmount (۰۱ §۵-۲۳-۸)', () => {
  it('uses ٬ and ٫ with Persian digits and , . with Latin digits', () => {
    expect(formatAmount(a('1234567.25'))).toBe('۱٬۲۳۴٬۵۶۷٫۲۵')
    expect(formatAmount(a('1234567.25'), { digits: 'latin' })).toBe('1,234,567.25')
    expect(formatAmount(a('999'))).toBe('۹۹۹')
    expect(formatAmount(a('0'))).toBe('۰')
  })
  it('shows negatives with a minus or in parentheses', () => {
    expect(formatAmount(a('-1500'))).toBe(`${FA_MINUS}۱٬۵۰۰`)
    expect(formatAmount(a('-1500'), { negative: 'parens' })).toBe('(۱٬۵۰۰)')
    expect(formatAmount(a('-1500'), { negative: 'parens', digits: 'latin' })).toBe('(1,500)')
    expect(formatAmount(a('-1500'), { digits: 'latin' })).toBe('-1,500')
  })
  it('toman is exact: IRR / 10 with one decimal when fractional, never rounded', () => {
    expect(formatAmount(a('123450'), { displayUnit: 'IRT' })).toBe('۱۲٬۳۴۵')
    expect(formatAmount(a('123456'), { displayUnit: 'IRT' })).toBe('۱۲٬۳۴۵٫۶')
    expect(formatAmount(a('5'), { displayUnit: 'IRT', digits: 'latin' })).toBe('0.5')
    expect(formatAmount(a('-123456'), { displayUnit: 'IRT', negative: 'parens' })).toBe('(۱۲٬۳۴۵٫۶)')
  })
  it('pads to the currency minor unit and appends a data-driven label', () => {
    expect(formatAmount(a('10'), { minFractionDigits: 2, digits: 'latin' })).toBe('10.00')
    expect(formatAmount(a('10.5'), { minFractionDigits: 2, digits: 'latin' })).toBe('10.50')
    expect(formatAmount(a('12500'), { unitLabel: 'ریال' })).toBe('۱۲٬۵۰۰ ریال')
    expect(formatAmount(a('12500'), { grouping: false, digits: 'latin' })).toBe('12500')
  })
  it('keeps 20-digit amounts exact (beyond 2^53)', () => {
    expect(formatAmount(a('99999999999999999999.9999'), { digits: 'latin' })).toBe('99,999,999,999,999,999,999.9999')
  })
})

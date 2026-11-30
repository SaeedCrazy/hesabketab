import { describe, expect, it } from 'vitest'
import { MoneyError, parseAmount, tryParseAmount } from '../src/index.ts'

describe('parseAmount (HkAmountInput contract)', () => {
  it('accepts all three digit systems and separators', () => {
    expect(parseAmount('۱۲٬۳۴۵')).toBe('12345')
    expect(parseAmount('١٢,٣٤٥')).toBe('12345')
    expect(parseAmount('12 345')).toBe('12345')
    expect(parseAmount(' 1,234,567 ')).toBe('1234567')
  })
  it('reads negatives from minus, trailing minus or parentheses', () => {
    expect(parseAmount('-۵۰۰')).toBe('-500')
    expect(parseAmount('\u{2212}500')).toBe('-500')
    expect(parseAmount('500-')).toBe('-500')
    expect(parseAmount('(۱٬۰۰۰)')).toBe('-1000')
  })
  it('converts toman to rial exactly (×10)', () => {
    expect(parseAmount('۱۲٬۳۴۵', { unit: 'IRT' })).toBe('123450')
    expect(parseAmount('۱۲٬۳۴۵٫۶', { unit: 'IRT' })).toBe('123456')
  })
  it('rejects more precision than the minor unit instead of rounding', () => {
    expect(() => parseAmount('12.5')).toThrow(MoneyError)
    expect(() => parseAmount('1.25', { unit: 'IRT' })).toThrow(/precision/u)
    expect(parseAmount('12.50', { minorUnit: 2 })).toBe('12.50')
    expect(parseAmount('12.5', { minorUnit: 2 })).toBe('12.50')
    expect(parseAmount('12.000')).toBe('12')
  })
  it('needs an explicit factor for IRR_NEW', () => {
    expect(() => parseAmount('1', { unit: 'IRR_NEW' })).toThrow(/factor/u)
    expect(parseAmount('1.5', { unit: 'IRR_NEW', irrNewFactor: '10000' })).toBe('15000')
  })
  it('rejects garbage, overflow and a bad minor unit', () => {
    for (const bad of ['', 'abc', '1.2.3', '١٢a', '--5', '12/5']) expect(tryParseAmount(bad)).toBeNull()
    expect(() => parseAmount('123456789012345678901')).toThrow(/20 integer digits/u)
    expect(() => parseAmount('1', { minorUnit: 5 })).toThrow(/minor_unit/u)
  })
})

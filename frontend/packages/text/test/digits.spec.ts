import fc from 'fast-check'
import { describe, expect, it } from 'vitest'
import { isAllDigits, toLatinDigits, toPersianDigits, withDigits } from '../src/index.ts'

describe('digits', () => {
  it('maps all three digit systems', () => {
    expect(toLatinDigits('۱۲۳٤٥٦789')).toBe('123456789')
    expect(toPersianDigits('12٣ ریال')).toBe('۱۲۳ ریال')
    expect(withDigits('1405/08/26', 'fa')).toBe('۱۴۰۵/۰۸/۲۶')
    expect(withDigits('۱۴۰۵', 'latin')).toBe('1405')
    expect(isAllDigits('۱۲3٤')).toBe(true)
    expect(isAllDigits('12a')).toBe(false)
    expect(isAllDigits('')).toBe(false)
  })
  it('round-trips any ASCII digit string', () => {
    fc.assert(
      fc.property(fc.stringMatching(/^[0-9]{0,30}$/u), (s) => {
        expect(toLatinDigits(toPersianDigits(s))).toBe(s)
      }),
    )
  })
})

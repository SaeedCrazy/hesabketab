import { describe, expect, it } from 'vitest'
import {
  MoneyError,
  abs,
  add,
  allocate,
  compare,
  convertUnit,
  equals,
  isAmount,
  isNegative,
  isZero,
  mul,
  neg,
  roundPerCurrency,
  sub,
  sum,
  toAmount,
  truncate,
} from '../src/index.ts'

const a = toAmount

describe('Amount arithmetic', () => {
  it('adds and subtracts keeping numeric scale like PostgreSQL', () => {
    expect(add(a('0.1'), a('0.2'))).toBe('0.3')
    expect(add(a('10.00'), a('5'))).toBe('15.00')
    expect(sub(a('5'), a('7.5'))).toBe('-2.5')
    expect(sum([a('1'), a('2.25'), a('-0.25')])).toBe('3.00')
    expect(neg(a('0'))).toBe('0')
    expect(abs(a('-3.5'))).toBe('3.5')
  })
  it('compares numerically, not lexically', () => {
    expect(compare(a('9'), a('10'))).toBe(-1)
    expect(equals(a('10'), a('10.00'))).toBe(true)
    expect(isZero(a('0.0000'))).toBe(true)
    expect(isNegative(a('-0.0001'))).toBe(true)
  })
  it('rounds per currency and truncates toward zero', () => {
    expect(roundPerCurrency(a('2.5'), 0)).toBe('3')
    expect(roundPerCurrency(a('-2.5'), 0)).toBe('-3')
    expect(roundPerCurrency(a('2.5'), 0, 'half_even')).toBe('2')
    expect(roundPerCurrency(a('3.5'), 0, 'half_even')).toBe('4')
    expect(roundPerCurrency(a('2.1'), 0, 'ceil')).toBe('3')
    expect(roundPerCurrency(a('-2.1'), 0, 'floor')).toBe('-3')
    expect(truncate(a('16.669'), 2)).toBe('16.66')
    expect(truncate(a('-1.99'), 0)).toBe('-1')
    expect(roundPerCurrency(a('16.6'), 2)).toBe('16.60')
    expect(() => roundPerCurrency(a('1'), 7)).toThrow(MoneyError)
  })
  it('multiplies by an exact decimal factor and rounds once', () => {
    expect(mul(a('100000'), '0.09', 0)).toBe('9000')
    expect(mul(a('33333'), '1.5', 0)).toBe('50000')
    expect(mul(a('33333'), '1.5', 0, 'truncate')).toBe('49999')
    expect(() => mul(a('1'), 'x', 0)).toThrow(MoneyError)
  })
  it('allocates by largest remainder, preserving the total', () => {
    expect(allocate(a('100'), ['1', '1', '1'], 0)).toEqual(['34', '33', '33'])
    expect(allocate(a('-100'), ['1', '1', '1'], 0)).toEqual(['-34', '-33', '-33'])
    expect(allocate(a('10.00'), ['3', '7'], 2)).toEqual(['3.00', '7.00'])
    expect(allocate(a('1'), ['0.5', '0.25', '0.25'], 0)).toEqual(['1', '0', '0'])
    expect(() => allocate(a('1'), [], 0)).toThrow(/no weights/u)
    expect(() => allocate(a('1'), ['0'], 0)).toThrow(/zero/u)
    expect(() => allocate(a('1'), ['-1'], 0)).toThrow(/non-negative/u)
    expect(() => allocate(a('1.5'), ['1'], 0)).toThrow(/more decimals/u)
  })
  it('converts units exactly and never rounds silently', () => {
    expect(convertUnit(a('123456'), 'IRR', 'IRT')).toBe('12345.6')
    expect(convertUnit(a('12345.6'), 'IRT', 'IRR')).toBe('123456')
    expect(convertUnit(a('12345'), 'IRR', 'IRR')).toBe('12345')
    expect(convertUnit(a('15000'), 'IRR', 'IRR_NEW', { irrNewFactor: '10000' })).toBe('1.5')
    expect(convertUnit(a('2'), 'IRR_NEW', 'IRT', { irrNewFactor: '10000' })).toBe('2000')
    expect(() => convertUnit(a('1'), 'IRR', 'IRR_NEW')).toThrow(/factor/u)
    expect(() => convertUnit(a('1'), 'IRR', 'IRR_NEW', { irrNewFactor: '3' })).toThrow(/exactly/u)
  })
  it('validates the JSON contract', () => {
    expect(isAmount('12.3456')).toBe(true)
    expect(isAmount('12.34567')).toBe(false)
    expect(isAmount('1e5')).toBe(false)
    expect(isAmount(12)).toBe(false)
    expect(isAmount('-0')).toBe(false)
    expect(toAmount('-0.00')).toBe('0.00')
    expect(() => toAmount('1.')).toThrow(MoneyError)
    expect(() => add(a('99999999999999999999'), a('1'))).toThrow(/20 integer digits/u)
  })
})

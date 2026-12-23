import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import {
  MoneyError,
  convertUnit,
  equals,
  mul,
  roundPerCurrency,
  toAmount,
  type AmountUnit,
  type RoundingMode,
} from '../src/index.ts'

/** همان فایلی که `hesabketab.kernel.money` و `ledger.round_amount` می‌خوانند */
interface MoneyVectors {
  rounding: { value: string; minor_unit: number; mode: RoundingMode; expected: string }[]
  products: { value: string; factor: string; minor_unit: number; mode: RoundingMode; expected: string }[]
  units: { value: string; from: AmountUnit; to: AmountUnit; factor: string | null; expected: string | null }[]
}
const golden = JSON.parse(
  readFileSync(new URL('../../../../testdata/money/rounding.json', import.meta.url), 'utf8'),
) as MoneyVectors

describe('money vectors shared with Python and SQL (INV-FE-03)', () => {
  it.each(golden.rounding)('$value to $minor_unit decimals, $mode, is $expected', (v) => {
    expect(equals(roundPerCurrency(toAmount(v.value), v.minor_unit, v.mode), toAmount(v.expected))).toBe(true)
  })
  it.each(golden.products)('$value × $factor, $mode, is $expected', (v) => {
    expect(equals(mul(toAmount(v.value), v.factor, v.minor_unit, v.mode), toAmount(v.expected))).toBe(true)
  })
  it.each(golden.units)('$value $from is $expected $to', (v) => {
    const convert = () =>
      convertUnit(toAmount(v.value), v.from, v.to, v.factor === null ? {} : { irrNewFactor: v.factor })
    if (v.expected === null) expect(convert).toThrow(MoneyError)
    else expect(equals(convert(), toAmount(v.expected))).toBe(true)
  })
})

import { describe, expect, it } from 'vitest'
import {
  addDays,
  fiscalPeriodOf,
  formatJalali,
  fromJalali,
  isIsoDate,
  isJalaliLeapYear,
  isValidJalali,
  jalaliInputProblem,
  jalaliMonthLength,
  parseJalaliInput,
  toJalali,
  toJalaliInput,
  todayIso,
  weekdayIndex,
} from '../src/index.ts'

describe('parseJalaliInput (۰۱ §۵-۲۳-۲)', () => {
  it.each([
    ['۱۴۰۵/۸/۲۶', '2026-11-17'],
    ['1405-08-26', '2026-11-17'],
    ['١٤٠٥.٠٨.٢٦', '2026-11-17'],
    [' 1405/9/7 ', '2026-11-28'],
    ['1403/12/30', '2025-03-20'],
    ['14060101', '2027-03-21'],
    ['۱۴۰۶۰۱۰۱', '2027-03-21'],
    ['1300/01/01', '1921-03-21'],
    ['1499/12/29', '2121-03-20'],
  ])('%s → %s', (input, iso) => {
    expect(parseJalaliInput(input)).toBe(iso)
  })
  it.each(['1405/13/01', '1405/07/31', '1404/12/30', '1405/8', '۱۴۰۵/۸/۲۶/۱', 'abcd/1/1', '', '1406010', '140601011'])(
    'rejects %s',
    (input) => {
      expect(parseJalaliInput(input)).toBeNull()
      expect(jalaliInputProblem(input)).toEqual({ reason: 'date' })
    },
  )
  // «2027/03/21» جلالی خوانده می‌شد و نقش تا سال ۲۶۴۸ میلادی اعتبار می‌گرفت
  it.each([
    ['2027/03/21', '2027-03-21'],
    ['۲۰۲۷-۳-۲۱', '2027-03-21'],
    ['20270321', '2027-03-21'],
    ['2027/02/29', null],
    ['1899/01/01', null],
    ['2101/01/01', null],
    ['1299/12/29', null],
    ['1500/01/01', null],
    ['0140/01/01', null],
  ])('a year that nobody means in Jalali is not read as one: %s', (input, gregorian) => {
    expect(parseJalaliInput(input)).toBeNull()
    expect(jalaliInputProblem(input)).toEqual({ reason: 'year', gregorian })
  })
})

describe('formatting and helpers', () => {
  it('formats with Persian names and digits', () => {
    expect(formatJalali('2026-11-17')).toBe('۱۴۰۵/۰۸/۲۶')
    expect(formatJalali('2026-11-17', 'D MMMM YYYY')).toBe('۲۶ آبان ۱۴۰۵')
    expect(formatJalali('2026-11-17', 'YYYY/MM/DD', { digits: 'latin' })).toBe('1405/08/26')
    expect(toJalaliInput('2026-03-21')).toBe('۱۴۰۵/۰۱/۰۱')
    expect(toJalaliInput('2026-03-21', 'latin')).toBe('1405/01/01')
  })
  it('converts both ways', () => {
    expect(toJalali('2026-11-28')).toEqual({ jy: 1405, jm: 9, jd: 7 })
    expect(fromJalali({ jy: 1405, jm: 1, jd: 1 })).toBe('2026-03-21')
    expect(() => fromJalali({ jy: 1405, jm: 12, jd: 30 })).toThrow(RangeError)
    expect(() => toJalali('2026-02-30')).toThrow(RangeError)
  })
  it('validates ISO dates strictly', () => {
    expect(isIsoDate('2024-02-29')).toBe(true)
    expect(isIsoDate('2023-02-29')).toBe(false)
    expect(isIsoDate('2026-1-1')).toBe(false)
  })
  it('starts the week on Saturday', () => {
    expect(weekdayIndex('2026-11-28')).toBe(0) // شنبه
    expect(weekdayIndex('2026-11-27')).toBe(6) // جمعه
  })
  it('computes the fiscal period for a year starting in Farvardin or Mehr', () => {
    expect(fiscalPeriodOf('2026-11-17')).toEqual({ fiscalYear: 1405, period: 8 })
    expect(fiscalPeriodOf('2026-11-17', 7)).toEqual({ fiscalYear: 1405, period: 2 })
    expect(fiscalPeriodOf('2026-04-01', 7)).toEqual({ fiscalYear: 1404, period: 7 })
    expect(() => fiscalPeriodOf('2026-04-01', 13)).toThrow(RangeError)
  })
  it('returns today in Tehran', () => {
    expect(todayIso(new Date('2026-11-27T21:00:00Z'))).toBe('2026-11-28')
    expect(todayIso(new Date('2026-11-27T20:00:00Z'))).toBe('2026-11-27')
  })
})

describe('regression: Gregorian leap-year January/February (jalaliday 3.1.1 is off by one; ADR 0007)', () => {
  it.each([
    ['1924-01-01', { jy: 1302, jm: 10, jd: 10 }],
    ['2024-02-29', { jy: 1402, jm: 12, jd: 10 }],
    ['2028-01-01', { jy: 1406, jm: 10, jd: 11 }],
    ['2028-02-29', { jy: 1406, jm: 12, jd: 10 }],
  ])('%s', (iso, j) => {
    expect(toJalali(iso)).toEqual(j)
    expect(fromJalali(j)).toBe(iso)
  })
})

describe('edge cases', () => {
  it('formats literal text, two-digit year and weekday names', () => {
    expect(formatJalali('2026-11-28', 'dddd D MMMM [سال] YY')).toBe('شنبه ۷ آذر سال ۰۵')
    expect(formatJalali('2026-11-28', 'M/D', { digits: 'latin' })).toBe('9/7')
  })
  it('adds days across years', () => {
    expect(addDays('2026-03-20', 1)).toBe('2026-03-21')
    expect(addDays('2024-03-01', -1)).toBe('2024-02-29')
  })
  it('rejects out-of-range years and months', () => {
    expect(() => jalaliMonthLength(1405, 0)).toThrow(RangeError)
    expect(() => isJalaliLeapYear(3178)).toThrow(RangeError)
    expect(isValidJalali({ jy: 1405, jm: 1, jd: 1.5 })).toBe(false)
  })
})

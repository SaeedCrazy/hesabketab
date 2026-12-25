import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import {
  formatJalali,
  fromJalali,
  isJalaliLeapYear,
  jalaliMonthLength,
  toJalali,
  todayIso,
  type JalaliDate,
} from '../src/index.ts'

interface JalaliVectors {
  source: string
  years: { jy: number; farvardin1: string; days: number }[]
  tehran_days: { utc: string; date: string; jalali: string }[]
}
// همان فایلی که پایتون می‌خواند: tools/codegen/gen_jalali_vectors.py آن را با jdatetime می‌سازد
const golden = JSON.parse(
  readFileSync(new URL('../../../../testdata/jalali/vectors.json', import.meta.url), 'utf8'),
) as JalaliVectors

const addDays = (iso: string, n: number): string => {
  const d = new Date(`${iso}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() + n)
  return d.toISOString().slice(0, 10)
}

describe(`@hk/jalali == ${golden.source} for every day of 1300..1500 (D-30, INV-FE-04)`, () => {
  it('covers 201 years', () => {
    expect(golden.years).toHaveLength(201)
  })
  it('agrees on leap years and month lengths', () => {
    const bad = golden.years.filter(
      (y) => isJalaliLeapYear(y.jy) !== (y.days === 366) || jalaliMonthLength(y.jy, 12) !== y.days - 336,
    )
    expect(bad).toEqual([])
  })
  it('maps every single day both ways', () => {
    const mismatches: string[] = []
    let days = 0
    for (const year of golden.years) {
      let iso = year.farvardin1
      for (let jm = 1; jm <= 12; jm++) {
        const len = jm <= 6 ? 31 : jm <= 11 ? 30 : year.days - 336
        for (let jd = 1; jd <= len; jd++) {
          const expected: JalaliDate = { jy: year.jy, jm, jd }
          const got = toJalali(iso)
          if (got.jy !== expected.jy || got.jm !== jm || got.jd !== jd)
            mismatches.push(`${iso} → ${JSON.stringify(got)}`)
          if (fromJalali(expected) !== iso)
            mismatches.push(`${JSON.stringify(expected)} → ${fromJalali(expected)} ≠ ${iso}`)
          iso = addDays(iso, 1)
          days++
        }
      }
    }
    expect(mismatches.slice(0, 10)).toEqual([])
    expect(days).toBe(golden.years.reduce((s, y) => s + y.days, 0))
  })
})

describe('today in Tehran is the same day as in Python (INV-FE-04)', () => {
  it.each(golden.tehran_days)('$utc is $jalali', ({ utc, date, jalali }) => {
    const today = todayIso(new Date(utc))
    expect(today).toBe(date)
    expect(formatJalali(today, 'YYYY-MM-DD', { digits: 'latin' })).toBe(jalali)
  })
})

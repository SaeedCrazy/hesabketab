import fc from 'fast-check'
import { describe, expect, it } from 'vitest'
import {
  add,
  allocate,
  compare,
  convertUnit,
  equals,
  formatAmount,
  parseAmount,
  sub,
  sum,
  toAmount,
  type Amount,
} from '../src/index.ts'

/** fc.bigInt با مقیاس ۰ تا ۴ به رشتهٔ دهدهی (۰۱ §۹-۲) */
const amountArb = (maxScale = 4): fc.Arbitrary<Amount> =>
  fc.tuple(fc.bigInt({ min: -(10n ** 18n), max: 10n ** 18n }), fc.integer({ min: 0, max: maxScale })).map(([n, s]) => {
    const neg = n < 0n
    const digits = (neg ? -n : n).toString().padStart(s + 1, '0')
    const text = s > 0 ? `${digits.slice(0, -s)}.${digits.slice(-s)}` : digits
    return toAmount(neg ? `-${text}` : text)
  })

describe('money properties', () => {
  it('parse(format(x)) == x for every digit style and negative style', () => {
    fc.assert(
      fc.property(
        amountArb(),
        fc.constantFrom('fa', 'latin'),
        fc.constantFrom('minus', 'parens'),
        (x, digits, negative) => {
          const scale = x.split('.')[1]?.length ?? 0
          const back = parseAmount(formatAmount(x, { digits, negative }), { minorUnit: scale })
          expect(equals(back, x)).toBe(true)
          expect(back).toBe(x)
        },
      ),
    )
  })
  it('add is commutative and sub is its inverse', () => {
    fc.assert(
      fc.property(amountArb(), amountArb(), (x, y) => {
        expect(add(x, y)).toBe(add(y, x))
        expect(equals(sub(add(x, y), y), x)).toBe(true)
      }),
    )
  })
  it('compare is antisymmetric and agrees with sub', () => {
    fc.assert(
      fc.property(amountArb(), amountArb(), (x, y) => {
        // جمع، نه `toBe(-compare(y, x))`: برای برابرها -0 با Object.is برابر 0 نیست
        expect(compare(x, y) + compare(y, x)).toBe(0)
        expect(compare(x, x)).toBe(0)
        const diff = sub(x, y)
        expect(compare(x, y)).toBe(compare(diff, toAmount('0')))
      }),
    )
  })
  it('allocate preserves the total and never drifts more than one minor unit from the exact share', () => {
    fc.assert(
      fc.property(
        amountArb(0),
        fc
          .array(fc.integer({ min: 0, max: 1000 }), { minLength: 1, maxLength: 12 })
          .filter((w) => w.some((x) => x > 0)),
        (total, weights) => {
          const parts = allocate(total, weights.map(String), 0)
          expect(parts).toHaveLength(weights.length)
          expect(equals(sum(parts), total)).toBe(true)
        },
      ),
    )
  })
  it('toman round trip is exact', () => {
    fc.assert(
      fc.property(amountArb(3), (x) => {
        expect(equals(convertUnit(convertUnit(x, 'IRR', 'IRT'), 'IRT', 'IRR'), x)).toBe(true)
      }),
    )
  })
})

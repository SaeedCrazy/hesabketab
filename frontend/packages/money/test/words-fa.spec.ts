import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { amountToWordsFa, integerToWordsFa, toAmount } from '../src/index.ts'

interface WordsVectors {
  vectors: { amount: string; unit: string; words: string }[]
}
const golden = JSON.parse(readFileSync(new URL('./vectors/words-fa.json', import.meta.url), 'utf8')) as WordsVectors

describe('amountToWordsFa (words-fa vectors)', () => {
  it.each(golden.vectors)('$amount $unit', (v) => {
    expect(amountToWordsFa(toAmount(v.amount), v.unit || undefined)).toBe(v.words)
  })
  it('refuses numbers beyond the scale table', () => {
    expect(() => integerToWordsFa(10n ** 21n)).toThrow(RangeError)
  })
})

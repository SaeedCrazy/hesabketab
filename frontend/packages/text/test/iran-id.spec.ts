import { describe, expect, it } from 'vitest'
import { IRAN_ID_VALIDATORS, gtinCheckDigit, type IranIdKind } from '../src/index.ts'
import { readGolden } from './golden.ts'

interface IdVectors {
  suite: string
  vectors: { id: string; kind: IranIdKind; input: string; valid: boolean }[]
}

const golden = readGolden('iran_id_vectors_v1.json') as IdVectors

describe('iran_id_vectors_v1 golden vectors (parity with ref.is_valid_*)', () => {
  it('covers every validator kind', () => {
    const kinds = new Set(golden.vectors.map((v) => v.kind))
    expect([...kinds].sort()).toEqual(Object.keys(IRAN_ID_VALIDATORS).sort())
  })
  it.each(golden.vectors)('$id ($kind) → $valid', (v) => {
    expect(IRAN_ID_VALIDATORS[v.kind](v.input)).toBe(v.valid)
  })
})

describe('gtinCheckDigit', () => {
  it('rejects bodies of the wrong length (ref.gtin_check_digit returns NULL)', () => {
    expect(gtinCheckDigit('123')).toBeNull()
    expect(gtinCheckDigit('12345678')).toBeNull()
    expect(gtinCheckDigit('400638133393')).toBe(1)
  })
})

import { describe, expect, it } from 'vitest'
import { buildTaxid, isValidTaxid, taxidControlString, verhoeffCheckDigit } from '../src/index.ts'
import { readGolden } from './golden.ts'

interface Built {
  memory: string
  day: number
  serial: number
  control: string
  taxid: string
  standard_verhoeff_taxid?: string
}
interface MoadianVectors {
  official: Built[]
  boundary: Built[]
  out_of_range: { memory: string; day: number; serial: number }[]
  accepted: string[]
  invalid: string[]
}
interface MigVectors {
  vectors: { taxid: string; valid: boolean; note: string }[]
}

const moadian = readGolden('moadian_taxid_vectors_v1.json') as MoadianVectors
const mig = readGolden('mig_taxid_v1.json') as MigVectors

describe('moadian_taxid_vectors_v1 (parity with tax.taxid_build / tax.taxid_valid)', () => {
  it.each([...moadian.official, ...moadian.boundary])('builds $taxid', (v) => {
    expect(taxidControlString(v.memory, v.day, BigInt(v.serial))).toBe(v.control)
    expect(buildTaxid(v.memory, v.day, BigInt(v.serial))).toBe(v.taxid)
    expect(isValidTaxid(v.taxid)).toBe(true)
  })
  it.each(moadian.official)('rejects the textbook-Verhoeff variant of $taxid', (v) => {
    expect(v.standard_verhoeff_taxid).toBeDefined()
    expect(isValidTaxid(v.standard_verhoeff_taxid ?? '')).toBe(false)
  })
  it.each(moadian.out_of_range)('out of range day=$day serial=$serial → null', (v) => {
    expect(buildTaxid(v.memory, v.day, BigInt(v.serial))).toBeNull()
  })
  it.each(moadian.accepted)('accepts %s', (t) => {
    expect(isValidTaxid(t)).toBe(true)
  })
  it.each(moadian.invalid)('rejects %s', (t) => {
    expect(isValidTaxid(t)).toBe(false)
  })
})

describe('mig_taxid_v1 (parity with migration.taxid_is_valid)', () => {
  it.each(mig.vectors)('$taxid → $valid ($note)', (v) => {
    expect(isValidTaxid(v.taxid)).toBe(v.valid)
  })
})

describe('verhoeffCheckDigit', () => {
  it('rejects non-digit input like the SQL twin (NULL)', () => {
    expect(verhoeffCheckDigit('12a')).toBeNull()
    expect(verhoeffCheckDigit('')).toBeNull()
  })
  it('rejects a memory that is not six characters', () => {
    expect(buildTaxid('ABC', 1, 1n)).toBeNull()
    expect(buildTaxid('ABCDEF', 1.5, 1n)).toBeNull()
    expect(buildTaxid('ABCDEF', 1, -1n)).toBeNull()
  })
})

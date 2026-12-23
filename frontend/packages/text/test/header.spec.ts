import { describe, expect, it } from 'vitest'
import { normHeader } from '../src/index.ts'
import { readGolden } from './golden.ts'

interface HeaderVectors {
  name: string
  version: number
  vectors: { input: string; expected: string }[]
}

const golden = readGolden('mig_header_norm_v1.json') as HeaderVectors

describe('mig_header_norm_v1 golden vectors (parity with migration.norm_header)', () => {
  it('is version 1', () => {
    expect(golden.version).toBe(1)
  })
  it.each(golden.vectors)('«$input» → «$expected»', (v) => {
    expect(normHeader(v.input)).toBe(v.expected)
    expect(normHeader(v.expected)).toBe(v.expected)
  })
  it("treats null like coalesce(p, '')", () => {
    expect(normHeader(null)).toBe('')
    expect(normHeader(undefined)).toBe('')
  })
})

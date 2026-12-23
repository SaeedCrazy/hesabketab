import fc from 'fast-check'
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { NORMALIZER_VERSION, faSearchKey, normalizeFa, normalizeFaIdent, normalizeFaText } from '../src/index.ts'

interface NormVectors {
  normalizer: string
  vectors: { id: string; input: string; text: string; ident: string; search: string }[]
}

const golden = JSON.parse(
  readFileSync(new URL('../../../../testdata/text/fa_norm_v1.json', import.meta.url), 'utf8'),
) as NormVectors

describe('fa-norm-v1 golden vectors: SQL, Python and TypeScript give the same text (INV-TXT-01, INV-FE-03)', () => {
  it('targets the same normalizer version', () => {
    expect(golden.normalizer).toBe(NORMALIZER_VERSION)
    expect(golden.vectors.length).toBeGreaterThanOrEqual(27)
  })
  it.each(golden.vectors)('$id', (v) => {
    expect(normalizeFaText(v.input)).toBe(v.text)
    expect(normalizeFaIdent(v.input)).toBe(v.ident)
    expect(faSearchKey(v.input)).toBe(v.search)
    expect(normalizeFa(v.input)).toBe(v.text)
    expect(normalizeFa(v.input, 'ident')).toBe(v.ident)
    expect(normalizeFa(v.input, 'search')).toBe(v.search)
  })
})

const faChars = fc.constantFrom(
  ...Array.from(
    '\u{064A}\u{0649}\u{0643}\u{06C1}\u{0627}\u{0628}\u{067E}\u{062A}\u{062B}\u{062C}\u{0686}\u{062D}\u{062E}\u{062F}\u{0630}\u{0631}\u{0632}\u{0698}\u{0633}\u{0634}\u{0635}\u{0636}\u{0637}\u{0638}\u{0639}\u{063A}\u{0641}\u{0642}\u{06A9}\u{06AF}\u{0644}\u{0645}\u{0646}\u{0648}\u{0647}\u{06CC}\u{06F0}\u{06F1}\u{06F2}\u{06F3}\u{06F4}\u{06F5}\u{06F6}\u{06F7}\u{06F8}\u{06F9}\u{0660}\u{0661}\u{0662}\u{0663}\u{0664}\u{0665}\u{0666}\u{0667}\u{0668}\u{0669}\u{0640}',
  ),
  '\u{200C}',
  '\u{200F}',
  '\u{200E}',
  ' ',
  '\t',
  '\n',
  '\r',
  '\u{00A0}',
  '\u{064B}',
  '\u{064E}',
  '\u{0651}',
  '\u{0654}',
  '\u{0301}',
  '\u{030C}',
  'A',
  'J',
  'z',
  '7',
)
const faString = fc.array(faChars, { maxLength: 40 }).map((a) => a.join(''))

describe('normalizer properties (INV-TXT-02)', () => {
  it.each(golden.vectors)('$id: the output is already normalized', (v) => {
    expect(normalizeFaText(v.text)).toBe(v.text)
    expect(normalizeFaIdent(v.ident)).toBe(v.ident)
    expect(faSearchKey(v.search)).toBe(v.search)
  })
  it('every mode is idempotent', () => {
    fc.assert(
      fc.property(faString, (s) => {
        expect(normalizeFaText(normalizeFaText(s))).toBe(normalizeFaText(s))
        expect(normalizeFaIdent(normalizeFaIdent(s))).toBe(normalizeFaIdent(s))
        expect(faSearchKey(faSearchKey(s))).toBe(faSearchKey(s))
      }),
    )
  })
  it('text output never has Arabic yeh/kaf, kashida, bidi marks, edge spaces or ZWNJ runs', () => {
    fc.assert(
      fc.property(faString, (s) => {
        const t = normalizeFaText(s)
        expect(t).not.toMatch(
          /[\u{064A}\u{0649}\u{0643}\u{0640}\u{200E}\u{200F}\r\t]|\u{200C}\u{200C}|^[ \n\u{200C}]|[ \n\u{200C}]$/u,
        )
      }),
    )
  })
  it('ident output has only ASCII digits and no ZWNJ or newline', () => {
    fc.assert(
      fc.property(faString, (s) => {
        expect(normalizeFaIdent(s)).not.toMatch(/[\u{06F0}-\u{06F9}\u{0660}-\u{0669}\u{200C}\n]/u)
      }),
    )
  })
})

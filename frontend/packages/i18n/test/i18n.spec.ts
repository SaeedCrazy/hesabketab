import { describe, expect, it } from 'vitest'
import en from '../src/generated/en.ts'
import fa from '../src/generated/fa.ts'
import { applyDocumentLocale, createHkI18n, directionOf, setLocale } from '../src/index.ts'

type Tree = { [k: string]: string | Tree }

function keys(tree: Tree, prefix = ''): string[] {
  return Object.entries(tree).flatMap(([k, v]) =>
    typeof v === 'string' ? [`${prefix}${k}`] : keys(v, `${prefix}${k}.`),
  )
}
function values(tree: Tree): string[] {
  return Object.values(tree).flatMap((v) => (typeof v === 'string' ? [v] : values(v)))
}

describe('message catalogs', () => {
  it('fa and en have exactly the same keys', () => {
    expect(keys(en).sort()).toEqual(keys(fa).sort())
  })
  it('keys follow <module>.<screen>.<element> (at least two segments, camelCase)', () => {
    const { errors, ...own } = fa
    expect(keys(own).filter((k) => !/^[a-z][a-zA-Z0-9]*(?:\.[a-zA-Z][a-zA-Z0-9]*)+$/u.test(k))).toEqual([])
    // متن خطا با خود کد کاتالوگ (<module>.<area>.<reason>) نشانی‌دهی می‌شود
    expect(keys(errors).filter((k) => !/^[a-z][a-z_]*(?:\.[a-z][a-z0-9_]*){2,}\.(?:title|detail)$/u.test(k))).toEqual(
      [],
    )
  })
  it('has no empty, HTML or untrimmed messages', () => {
    for (const v of [...values(fa), ...values(en)]) {
      expect(v.trim()).toBe(v)
      expect(v.length).toBeGreaterThan(0)
      expect(v).not.toMatch(/<[a-z/]/iu)
    }
  })
  it('Persian messages use Persian yeh and kaf only (no Arabic ي ك)', () => {
    expect(values(fa).filter((v) => /[\u{064A}\u{0643}]/u.test(v))).toEqual([])
  })
  it('every message compiles and renders in both locales', async () => {
    const i18n = createHkI18n()
    for (const k of keys(fa)) expect(i18n.global.t(k, { year: '۱۴۰۵' })).not.toBe(k)
    await setLocale(i18n, 'en')
    for (const k of keys(fa)) expect(i18n.global.t(k, { year: '1405' })).not.toBe(k)
  })
})

describe('locale and direction', () => {
  it('fa is RTL by default and en is LTR after lazy loading', async () => {
    expect(directionOf('fa')).toBe('rtl')
    expect(directionOf('en')).toBe('ltr')
    const i18n = createHkI18n()
    applyDocumentLocale('fa')
    expect(document.documentElement.getAttribute('dir')).toBe('rtl')
    expect(document.documentElement.lang).toBe('fa')
    expect(i18n.global.t('common.appName')).toBe('حساب‌کتاب')
    await setLocale(i18n, 'en')
    expect(document.documentElement.getAttribute('dir')).toBe('ltr')
    expect(i18n.global.t('common.appName')).toBe('HesabKetab')
    await setLocale(i18n, 'fa')
    expect(document.documentElement.getAttribute('dir')).toBe('rtl')
  })
})

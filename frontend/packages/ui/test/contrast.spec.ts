import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { contrast } from './contrast.ts'

/**
 * کنتراست WCAG 2.2 AA همهٔ جفت‌های توکن که برای متن به کار می‌روند، در هر سه تم (۰۱ §۵-۲۳-۱۰، D-23).
 * منبع حقیقت همان فایل‌های CSS است، نه یک کپی. token-usage.spec.ts تضمین می‌کند کامپوننت‌ها فقط همین توکن‌ها را
 * برای متن و پس‌زمینه به کار ببرند، پس این ماتریس همهٔ جفت‌های ممکن را پوشش می‌دهد.
 */
const STYLES = resolve(dirname(fileURLToPath(import.meta.url)), '../src/styles')
const read = (f: string) => readFileSync(resolve(STYLES, f), 'utf8')

const RAW_PALETTE = /^(ink-\d+|bone|brand-\d+|mint-\d+|rose-\d+|amber-\d+)$/u

function declarations(css: string): Map<string, string> {
  const out = new Map<string, string>()
  for (const m of css.matchAll(/--color-([a-z0-9-]+):\s*([^;]+);/gu)) {
    if (m[1] && m[2] && !RAW_PALETTE.test(m[1])) out.set(m[1], m[2].trim())
  }
  return out
}

function block(css: string, selector: string): string {
  const start = css.indexOf(selector)
  if (start < 0) throw new Error(`missing ${selector}`)
  const open = css.indexOf('{', start)
  return css.slice(open + 1, css.indexOf('}', open))
}

const themesCss = read('themes.css')
const THEMES = {
  dark: declarations(read('tokens.css')),
  light: declarations(block(themesCss, ":root[data-theme='light']")),
  hc: declarations(block(themesCss, ":root[data-theme='hc']")),
} as const

const TEXT = [
  'text-strong',
  'text-default',
  'text-secondary',
  'text-muted',
  'text-brand',
  'success',
  'danger',
  'warning',
]
const SURFACES = ['surface-base', 'surface-sunken', 'surface-raised', 'surface-overlay', 'surface-hover']
const SOLID_PAIRS: [string, string][] = [
  ['text-on-brand', 'brand-solid'],
  ['text-on-brand', 'brand-solid-hover'],
  ['text-on-danger', 'danger-solid'],
  ['success', 'success-soft'],
  ['danger', 'danger-soft'],
  ['warning', 'warning-soft'],
  ['text-brand', 'brand-soft'],
  ['text-default', 'neutral-soft'],
]
/** اجزای غیرمتنی (WCAG 1.4.11): مرز فیلد، حلقهٔ فوکوس و نشانگر برند منوی فعال ≥ ۳:۱ */
const NON_TEXT: [string, string[]][] = [
  ['border-field', SURFACES.filter((s) => s !== 'surface-hover')],
  ['focus-ring', SURFACES],
  ['brand-solid', ['surface-hover', 'surface-sunken']],
]

type ThemeName = keyof typeof THEMES
const color = (theme: ThemeName, token: string): string => {
  const v = THEMES[theme].get(token)
  if (!v) throw new Error(`${theme}: --color-${token} is not defined`)
  return v
}

describe('design-mandated fixes (D-23 / ۰۱ §۵-۲۳-۱۱)', () => {
  it('ONE CAFE text-ink-400 on ink-850 failed (3.63:1); text-muted #85858e passes (5.24:1)', () => {
    expect(contrast('#6b6b74', '#0f0f11')).toBeLessThan(4.5)
    expect(contrast('#6b6b74', '#0f0f11')).toBeCloseTo(3.63, 2)
    expect(color('dark', 'text-muted')).toBe('#85858e')
    expect(contrast('#85858e', '#0f0f11')).toBeCloseTo(5.24, 2)
  })
  it('white on one-500 failed (3.29:1); primary button background #d63a0c passes (4.70:1)', () => {
    expect(contrast('#ffffff', '#ff4f1a')).toBeCloseTo(3.29, 2)
    expect(color('dark', 'brand-solid')).toBe('#d63a0c')
    expect(contrast('#ffffff', '#d63a0c')).toBeCloseTo(4.7, 1)
  })
})

describe.each(Object.keys(THEMES) as ThemeName[])('theme %s (INV-FE-07)', (theme) => {
  it('defines every semantic token (no inheritance from another theme)', () => {
    expect([...THEMES[theme].keys()].sort()).toEqual([...THEMES.dark.keys()].sort())
  })
  it.each(TEXT.flatMap((t) => SURFACES.map((s) => [t, s] as const)))('text %s on %s ≥ 4.5:1', (t, s) => {
    expect(contrast(color(theme, t), color(theme, s))).toBeGreaterThanOrEqual(4.5)
  })
  it.each(SOLID_PAIRS)('text %s on %s ≥ 4.5:1', (t, s) => {
    expect(contrast(color(theme, t), color(theme, s))).toBeGreaterThanOrEqual(4.5)
  })
  it.each(NON_TEXT.flatMap(([c, ss]) => ss.map((s) => [c, s] as const)))('non-text %s against %s ≥ 3:1', (c, s) => {
    expect(contrast(color(theme, c), color(theme, s))).toBeGreaterThanOrEqual(3)
  })
})

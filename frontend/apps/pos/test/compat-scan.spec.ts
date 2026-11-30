import { describe, expect, it } from 'vitest'
import { toChrome88Css } from '../compat/chrome88.ts'
import { MODERN_POLYFILLS } from '../compat/polyfills.ts'
import { scanCss, scanJs } from '../scripts/compat/scan.ts'

const unsupported = (fs: { status: string; feature: string }[]) =>
  fs.filter((f) => f.status === 'unsupported').map((f) => f.feature)

/** نمونهٔ کوچک از الگوهایی که Tailwind 4 در خروجی ردهٔ A تولید می‌کند (کمینهٔ Chrome 111) */
const TAILWIND4_SAMPLE = `
@layer theme, base, components, utilities;
@layer base {
  button, input, ::file-selector-button { font: inherit; }
  ::-webkit-date-and-time-value { min-height: 1lh; }
}
@layer utilities {
  .rounded-full { border-radius: calc(infinity * 1px); }
  .min-h-dvh { min-height: 100dvh; }
  .-translate-y-1\\/2 { --tw-translate-y: -50%; translate: var(--tw-translate-x) var(--tw-translate-y); }
  .scale-95 { --tw-scale-x: 95%; --tw-scale-y: 95%; scale: var(--tw-scale-x) var(--tw-scale-y); }
  .bg-x\\/50 {
    background-color: color-mix(in srgb, #d63a0c 50%, transparent);
    @supports (color: color-mix(in lab, red, red)) {
      background-color: color-mix(in oklab, var(--color-x) 50%, transparent);
    }
  }
  .text-o { color: oklch(63.7% 0.237 25.331); }
  .card { &:hover { color: red; } }
  @media (width >= 48rem) { .md\\:grid { display: grid; } }
}
.unlayered { color: blue; }
`

describe('scanner detects what Chromium 88 lacks', () => {
  it('flags the raw Tailwind 4 sample', () => {
    const found = new Set(unsupported(scanCss(TAILWIND4_SAMPLE, 'raw.css')))
    for (const f of [
      'css-at:layer',
      'css-sel:file-selector-button',
      'css-value:calc-infinity',
      'css-value:viewport-units-dsl',
      'css-prop:individual-transform',
      'css-value:oklch-oklab-lab-lch',
      'css-sel:nesting',
      'css-media:range-syntax',
    ]) {
      expect(found, f).toContain(f)
    }
  })
  it('treats color-mix inside a matching @supports as guarded, not unsupported', () => {
    const fs = scanCss(
      '@supports (color: color-mix(in lab, red, red)) { .a { color: color-mix(in oklab, red 50%, blue); } }',
      'g.css',
    )
    expect(fs.map((f) => f.status)).toEqual(['guarded'])
  })
  it('accepts a declaration preceded by a compatible fallback', () => {
    const fs = scanCss('.a { min-height: 100vh; min-height: 100dvh; }', 'f.css')
    expect(fs.map((f) => f.status)).toEqual(['fallback'])
  })
  it('flags post-88 syntax and unpolyfilled APIs in JS', () => {
    expect(unsupported(scanJs('class A { static { x = 1 } }', 'a.js'))).toContain('js-syntax:class-static-block')
    expect(unsupported(scanJs('await Promise.resolve(1)', 'b.js'))).toContain('js-syntax:top-level-await')
    expect(unsupported(scanJs('class A { #x; m(o) { return #x in o } }', 'c.js'))).toContain('js-syntax:private-in')
    expect(unsupported(scanJs('const r = /a/d', 'd.js'))).toContain('js-syntax:regexp-d-flag')
    expect(unsupported(scanJs('const r = /a/v', 'e.js'))).toContain('js-syntax:beyond-es2022')
    expect(unsupported(scanJs('[1].at(-1); Object.hasOwn({}, "a"); structuredClone({})', 'f.js', []))).toEqual([
      'js-api:at',
      'js-api:hasOwn',
      'js-api:structuredClone',
    ])
  })
  it('accepts ES2021/ES2022 features Chromium 88 has', () => {
    const code =
      'class A { #p = 1; static s = 2; #m() { return this.#p ?? 0 } } let x = null; x ||= 1_000; a?.b; 10n; import("./x.js")'
    expect(scanJs(code, 'ok.js')).toEqual([])
  })
  it('counts an API as covered only when every polyfill for it is configured', () => {
    expect(scanJs('a.toSorted()', 'p.js', MODERN_POLYFILLS).map((f) => f.status)).toEqual(['polyfilled'])
    expect(scanJs('a.findLast()', 'p.js', MODERN_POLYFILLS).map((f) => f.status)).toEqual(['unsupported'])
  })
})

describe('toChrome88Css (the tier-B CSS pipeline)', () => {
  it('lowers the Tailwind 4 sample to CSS with no unsupported feature left', async () => {
    const out = await toChrome88Css(TAILWIND4_SAMPLE, 'sample.css')
    const left = scanCss(out, 'out.css').filter((f) => f.status === 'unsupported' && f.feature !== 'css-value:lh-unit')
    expect(left).toEqual([])
    expect(out).not.toContain('@layer')
    expect(out).toContain('9999px')
    expect(out).toMatch(/min-height:100vh;min-height:100dvh/u)
    expect(out).toMatch(/transform:translate\(var\(--tw-translate-x\),\s*var\(--tw-translate-y\)\)/u)
    expect(out).not.toContain('::file-selector-button')
    expect(out).toMatch(/@media \(min-width:\s*48rem\)/u)
  })
  it('keeps the cascade order when flattening layers (later layers and unlayered rules still win)', async () => {
    const out = await toChrome88Css(
      '@layer base, utilities; @layer utilities { .x { color: red } } @layer base { .x { color: blue } } .x { color: green }',
      'order.css',
    )
    const base = out.indexOf('#00f')
    const util = out.indexOf('red')
    const unlayered = out.indexOf('green')
    expect([base, util, unlayered].every((i) => i >= 0)).toBe(true)
    // لایهٔ پایین‌تر کم‌اولویت‌ترین است: selector آن کمترین :not(#\#) را دارد
    const spec = (needle: string) =>
      (out.slice(0, out.indexOf(needle)).split('}').pop() ?? '').split(':not(#\\#)').length
    expect(spec('#00f')).toBeLessThan(spec('red'))
    expect(spec('red')).toBeLessThan(spec('green'))
  })
})

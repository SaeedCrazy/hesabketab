import { describe, expect, it } from 'vitest'
import { toChrome88Css } from '../compat/chrome88.ts'
import { API_POLYFILLS, MODERN_POLYFILLS } from '../compat/polyfills.ts'
import { LATE_GLOBALS, LATE_METHODS, LATE_STATICS } from '../scripts/compat/features.ts'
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
  it.each([
    ['crypto.randomUUID()', 'js-api:crypto.randomUUID', 92],
    ['window.crypto.randomUUID()', 'js-api:crypto.randomUUID', 92],
    ['const c = crypto; c.randomUUID()', 'js-api:randomUUID', 92],
    ['throw new Error("x", { cause: e })', 'js-api:Error.cause', 93],
    ['throw TypeError(`x`, { "cause": e })', 'js-api:Error.cause', 93],
    ['class E extends Error { constructor(m, c) { super(m, { cause: c }) } }', 'js-api:Error.cause', 93],
    ['Intl.supportedValuesOf("currency")', 'js-api:Intl.supportedValuesOf', 99],
    ['await0(navigator.storage.getDirectory())', 'js-api:getDirectory', 109],
    ['fetch("/x", { signal: AbortSignal.timeout(5) })', 'js-api:AbortSignal.timeout', 103],
    ['AbortSignal.any([a, b])', 'js-api:AbortSignal.any', 116],
    ['new Intl.NumberFormat("fa").formatRange(1, 2)', 'js-api:formatRange', 106],
    ['const n = new Intl.NumberFormat("fa"); n.formatRangeToParts(1, 2)', 'js-api:formatRangeToParts', 106],
    // Chrome 88 رومیزی دارد، Android WebView نه
    ['new SharedWorker("w.js")', 'js-api:SharedWorker', 148],
    ['Notification.requestPermission()', 'js-api:Notification', 999],
    ['navigator.permissions.query(p)', 'js-api:navigator.permissions', 999],
    ['navigator.usb.requestDevice(o)', 'js-api:navigator.usb', 999],
    ['navigator.share({ title })', 'js-api:navigator.share', 999],
    ['reg.showNotification("x")', 'js-api:showNotification', 999],
    ['[1, 2].with(0, 3)', 'js-api:with', 110],
    ['document.startViewTransition(() => {})', 'js-api:document.startViewTransition', 111],
    ['document["startViewTransition"](f)', 'js-api:document.startViewTransition', 111],
    ['document[`startViewTransition`](f)', 'js-api:document.startViewTransition', 111],
    ['el.showPopover()', 'js-api:showPopover', 114],
    ['const { hasOwn } = Object; hasOwn(a, "b")', 'js-api:hasOwn', 93],
    ['const { hasOwn: h } = Object; h(a, "b")', 'js-api:hasOwn', 93],
    ['let f; ({ randomUUID: f } = crypto)', 'js-api:crypto.randomUUID', 92],
    ['const { timeout } = AbortSignal', 'js-api:AbortSignal.timeout', 103],
    ['Promise.try(f)', 'js-api:Promise.try', 128],
    ['new Set(a).union(b)', 'js-api:union', 122],
    ['Temporal.Now.instant()', 'js-api:Temporal', 144],
    ['new EyeDropper().open()', 'js-api:EyeDropper', 999],
    ['reportError(e)', 'js-api:reportError', 95],
    ['navigator.userAgentData.mobile', 'js-api:navigator.userAgentData', 119],
  ])('flags the post-88 API in %s', (code, feature, minChrome) => {
    const hit = scanJs(code, 'x.js', []).find((f) => f.status === 'unsupported')
    expect(hit).toMatchObject({ feature, minChrome })
  })
  it.each([
    ['if ("startViewTransition" in document) document.startViewTransition(f)', 'guarded'],
    ['a && `startViewTransition` in document && document.startViewTransition(f)', 'guarded'],
    ['if (!document.startViewTransition) return0(); else document.startViewTransition(f)', 'guarded'],
    ['function g() { if (!document.startViewTransition) return f(); document.startViewTransition(f) }', 'guarded'],
    ['crypto.randomUUID ? crypto.randomUUID() : fallback()', 'guarded'],
    ['crypto.randomUUID?.()', 'guarded'],
    ['typeof structuredClone == "function" && structuredClone(a)', 'guarded'],
    ['typeof structuredClone < `u` ? structuredClone(a) : b', 'guarded'],
    // شرط وارونه یا بی‌ربط محافظت نیست
    ['if (!document.startViewTransition) document.startViewTransition(f)', 'unsupported'],
    ['"startViewTransition" in document || document.startViewTransition(f)', 'unsupported'],
    ['if (document.hidden) document.startViewTransition(f)', 'unsupported'],
    ['crypto.randomUUID ? fallback() : crypto.randomUUID()', 'unsupported'],
    ['if (crypto.randomUUID()) f()', 'unsupported'],
    ['if (crypto.randomUUID || a) crypto.randomUUID()', 'unsupported'],
    ['typeof structuredClone == "undefined" && structuredClone(a)', 'unsupported'],
    ['function g() { if (!document.startViewTransition) f(); document.startViewTransition(f) }', 'unsupported'],
  ])('reads feature detection with its polarity: %s', (code, last) => {
    expect(scanJs(code, 'x.js', []).at(-1)?.status).toBe(last)
  })
  it('does not take user names for browser APIs', () => {
    const code = `
      import { reportError } from './log.js'
      const queue = { draw() {}, timeout: 3, any: 1 }
      queue.draw(); queue.timeout; reportError(1)
      class Range2 { with(a, b) { return this } } new Range2().with(1, 2)
      function f(Temporal) { return Temporal.x }
      const d = new Intl.DateTimeFormat('fa'); d.formatRange(a, b); new Intl.DateTimeFormat().formatRange(a, b)
      entry.getDirectory('x', {}); api.fetch(1); session.login(); cart.share(); moment.with({ day: 1 })
      new Failure('x', { cause: 1 }); new Error('x', { code: 1 })`
    expect(scanJs(code, 'own.js', [])).toEqual([])
  })
  it.each([
    ['overflow: hidden clip', 'css-value:overflow-clip'],
    ['overflow-x: clip', 'css-value:overflow-clip'],
    ['width: calc(sin(30deg) * 1px)', 'css-value:trigonometric'],
    ['transition-timing-function: linear(0, 0.5 20%, 1)', 'css-value:linear-easing'],
    ['animation: spin 1s linear(0, 1)', 'css-value:linear-easing'],
    ['background-image: image-set("a.png" 1x)', 'css-value:image-set'],
    ['grid-template-columns: subgrid', 'css-value:subgrid'],
    ['grid-template: subgrid / 1fr', 'css-value:subgrid'],
    ['mask-image: url(a.svg)', 'css-prop:mask-image'],
    ['mask: url(a.svg)', 'css-prop:mask'],
    ['view-transition-name: x', 'css-prop:view-transition-name'],
    ['anchor-name: --a', 'css-prop:anchor-name'],
    ['justify-content: safe center', 'css-value:align-safe-unsafe'],
    ['width: stretch', 'css-value:size-stretch'],
    ['background: linear-gradient(in oklab, red, blue)', 'css-value:gradient-interpolation'],
    ['background: linear-gradient(to right in oklab, red, blue)', 'css-value:gradient-interpolation'],
    ['white-space-collapse: preserve', 'css-prop:white-space-collapse'],
    ['line-height: round(1.5em, 1px)', 'css-value:math-round-mod-rem'],
  ])('flags the post-88 CSS declaration %s', (decl, feature) => {
    expect(unsupported(scanCss(`.a { ${decl} }`, 'x.css'))).toEqual([feature])
  })
  it('flags post-88 at-rules, pseudo selectors and media features from the MDN data', () => {
    const css = `
      @view-transition { navigation: auto }
      @font-feature-values F { @styleset { a: 1 } }
      details::details-content { color: red }
      input:autofill { color: red }
      [popover]:popover-open { color: red }
      @media (forced-colors: active) { a { color: red } }
      @media (scripting: none) { a { color: red } }`
    expect(unsupported(scanCss(css, 'x.css'))).toEqual([
      'css-at:view-transition',
      'css-at:font-feature-values',
      'css-sel:details-content',
      'css-sel:autofill',
      'css-sel:popover-open',
      'css-media:forced-colors',
      'css-media:scripting',
    ])
  })
  it('accepts CSS that Chromium 88 has', () => {
    const css = `
      .a:is(b, c):not(.x):focus-visible::before { transition: all 1s linear; overflow: clip2; outline: 1px solid; inset: 0;
        aspect-ratio: 1; background: linear-gradient(to right, red, blue); clip: rect(0, 0, 0, 0); clip-path: inset(50%);
        -webkit-mask-image: url(a.svg); background-image: -webkit-image-set("a.png" 1x); width: min(1rem, 2vmin);
        display: grid; flex: 1 1 auto; justify-content: space-between; color: var(--clip); white-space: pre-wrap }
      .group\\:has\\(x\\) , [data-x=":has(a)"] { color: red }
      @keyframes k { from { opacity: 0 } 50% { opacity: 1 } }
      @media (prefers-reduced-motion: reduce) and (min-width: 1px) { a { color: red } }`
    expect(scanCss(css, 'ok.css')).toEqual([])
  })
  it('reads @supports as Chromium 88 evaluates it, not by the name in its text', () => {
    const inside = (condition: string) =>
      scanCss(`@supports ${condition} { .a { color: color-mix(in oklab, red, blue) } }`, 's.css').map((f) => f.status)
    for (const skipped of [
      '(color: color-mix(in lab, red, red))',
      '(display: grid) and (color: color-mix(in lab, red, red))',
      '(not (display: grid)) or (mask-image: none)',
      'not (display: grid)',
      '(overflow: clip)',
      'selector(:has(a))',
      'font-tech(color-COLRv1)',
      'not font-tech(color-COLRv1)',
      '((color: oklch(0 0 0)))',
      '(-moz-orient: inline)',
    ])
      expect(inside(skipped), skipped).toEqual(['guarded'])
    for (const applied of [
      'not (color: color-mix(in lab, red, red))',
      '(display: grid)',
      '(display: grid) or (color: color-mix(in lab, red, red))',
      'not ((color: color-mix(in lab, red, red)) and (display: grid))',
      'not selector(:has(a))',
      'selector(:focus-visible)',
      '(-webkit-mask-image: none)',
      // دادهٔ کافی نیست: محافظت به شمار نمی‌آید
      '(-webkit-made-up: 1)',
      '(made-up: 1)',
    ])
      expect(inside(applied), applied).toEqual(['unsupported'])
  })
  it('does not count an outer or unrelated @supports', () => {
    const css = '@supports (display: grid) { @media print { .a { mask-image: none } } } .b { mask-image: none }'
    expect(scanCss(css, 'n.css').map((f) => f.status)).toEqual(['unsupported', 'unsupported'])
  })
  it('counts a fallback only when Chromium 88 really uses it', () => {
    const status = (body: string) => scanCss(`.a { ${body} }`, 'f.css').map((f) => f.status)
    // var(): اعلان دوم هنگام تجزیه معتبر است و جایگزین را کنار می‌زند
    expect(status('min-height: 100vh; min-height: calc(100dvh - var(--x))')).toEqual(['unsupported'])
    expect(status('min-height: 100dvh; min-height: 100svh')).toEqual(['unsupported', 'unsupported'])
    expect(status('-webkit-mask-image: url(a.svg); mask-image: url(a.svg)')).toEqual(['fallback'])
    expect(status('mask-image: url(a.svg); -webkit-mask-image: url(a.svg)')).toEqual(['fallback'])
    expect(status('background-image: url(a.png); background-image: image-set("a.png" 1x)')).toEqual(['fallback'])
  })
  it('keeps the polyfill table in step with the MDN data', () => {
    for (const [name, { minChrome }] of Object.entries(API_POLYFILLS)) {
      const known = LATE_METHODS.get(name) ?? LATE_GLOBALS.get(name)
      const statics = [...LATE_STATICS.values()].map((m) => m.get(name)).filter((v) => v !== undefined)
      expect(minChrome, name).toBe(known ?? Math.min(...statics))
    }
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

/**
 * اسکنر سازگاری Chromium 88 برای build ردهٔ B صندوق (spike R-01، ADR 0005؛ ۰۱ §۵-۲۳-۷).
 *
 * هر فایل CSS و JS خروجی را تجزیه می‌کند و هر قابلیتی را که Chromium 88 ندارد گزارش می‌کند؛ اگر حتی یک یافتهٔ
 * پوشش‌نیافته بماند، کد خروج ۱ است و `pnpm -r build` می‌شکند. یافته پوشش‌یافته است فقط اگر:
 *  - CSS: درون `@supports` باشد که همان قابلیت را می‌آزماید، یا اعلانِ پیشین همان ویژگی جایگزین سازگار داشته باشد
 *    (الگوی progressive enhancement؛ Chromium 88 اعلان نامعتبر را دور می‌اندازد و جایگزین را نگه می‌دارد)؛
 *  - JS (API): polyfill همان API در `compat/polyfills.ts` و در فهرست `MODERN_POLYFILLS` باشد؛
 *  - یا در `ALLOWED` با دلیل صریح آمده باشد.
 *
 *    node scripts/compat/scan.ts dist [--report test-results/compat-chrome88.json]
 */
import { readFileSync, readdirSync, statSync, mkdirSync, writeFileSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import * as acorn from 'acorn'
import * as walk from 'acorn-walk'
import postcss, { type AtRule, type ChildNode, type Container, type Declaration } from 'postcss'
import { API_POLYFILLS, MODERN_POLYFILLS } from '../../compat/polyfills.ts'

export const TARGET_CHROME = 88

export interface Finding {
  file: string
  kind: 'css' | 'js' | 'html'
  feature: string
  minChrome: number
  detail: string
  status: 'unsupported' | 'guarded' | 'fallback' | 'polyfilled' | 'allowed'
  reason?: string
}

/** قابلیت‌های پس از ۸۸ که آگاهانه پذیرفته شده‌اند (نبودشان در ۸۸ چیدمان یا کارکرد را نمی‌شکند) */
export const ALLOWED: readonly { feature: string; reason: string }[] = [
  { feature: 'css-prop:scrollbar-width', reason: 'فقط ظاهر نوار پیمایش؛ در ۸۸ نوار پیش‌فرض نمایش داده می‌شود' },
  { feature: 'css-prop:scrollbar-color', reason: 'فقط ظاهر نوار پیمایش؛ در ۸۸ نوار پیش‌فرض نمایش داده می‌شود' },
  { feature: 'css-prop:text-wrap', reason: 'فقط شکست سطر متوازن عنوان؛ در ۸۸ شکست عادی' },
  { feature: 'css-prop:text-decoration-thickness', reason: 'فقط ضخامت زیرخط پیوند (Chrome 89)' },
  { feature: 'css-prop:accent-color', reason: 'فقط رنگ کنترل‌های بومی (Chrome 93)' },
  {
    feature: 'css-media:prefers-contrast',
    reason: 'شرط media ناشناخته در ۸۸ نادرست ارزیابی می‌شود؛ تم پرکنتراست دستی هم هست',
  },
  {
    feature: 'css-value:lh-unit',
    reason:
      'فقط `min-height: 1lh` در preflight برای ::-webkit-date-and-time-value (اصلاح Safari)؛ در ۸۸ نادیده گرفته می‌شود',
  },
]

// ---------------------------------------------------------------------------------------------------- CSS

interface CssCheck {
  feature: string
  minChrome: number
  /** آزمون روی متن مقدار اعلان */
  value?: RegExp
  /** نام ویژگی */
  prop?: RegExp
  /** آزمون روی selector */
  selector?: RegExp
  /** نام at-rule */
  atRule?: RegExp
  /** متن شرط media */
  media?: RegExp
  /** نشانهٔ همین قابلیت در شرط `@supports` (برای تشخیص «محافظت‌شده») */
  supportsToken?: RegExp
}

const CSS_CHECKS: readonly CssCheck[] = [
  { feature: 'css-at:layer', minChrome: 99, atRule: /^layer$/u },
  { feature: 'css-at:container', minChrome: 105, atRule: /^container$/u },
  { feature: 'css-at:scope', minChrome: 118, atRule: /^scope$/u },
  { feature: 'css-at:starting-style', minChrome: 117, atRule: /^starting-style$/u },
  { feature: 'css-at:counter-style', minChrome: 91, atRule: /^counter-style$/u },
  { feature: 'css-at:font-palette-values', minChrome: 101, atRule: /^font-palette-values$/u },
  { feature: 'css-value:color-mix', minChrome: 111, value: /\bcolor-mix\(/u, supportsToken: /color-mix/u },
  {
    feature: 'css-value:oklch-oklab-lab-lch',
    minChrome: 111,
    value: /\b(?:oklch|oklab|lab|lch)\(/u,
    supportsToken: /\b(?:oklch|oklab|lab|lch)\(/u,
  },
  { feature: 'css-value:hwb', minChrome: 101, value: /\bhwb\(/u },
  {
    feature: 'css-value:color-function',
    minChrome: 111,
    value: /\bcolor\(\s*(?:display-p3|srgb|rec2020|a98-rgb|prophoto-rgb|xyz)/u,
  },
  {
    feature: 'css-value:relative-color',
    minChrome: 119,
    value: /\b(?:rgb|hsl|hwb|lab|lch|oklab|oklch|color)\(\s*from\s/u,
    supportsToken: /\bfrom\s/u,
  },
  { feature: 'css-value:light-dark', minChrome: 123, value: /\blight-dark\(/u },
  { feature: 'css-value:calc-infinity', minChrome: 116, value: /\binfinity\b/u },
  { feature: 'css-value:viewport-units-dsl', minChrome: 108, value: /\d(?:[dsl]v(?:h|w|i|b|min|max))\b/u },
  { feature: 'css-value:container-units', minChrome: 105, value: /\d(?:cq(?:w|h|i|b|min|max))\b/u },
  { feature: 'css-value:lh-unit', minChrome: 109, value: /\dr?lh\b/u },
  { feature: 'css-value:math-round-mod-rem', minChrome: 125, value: /(?:^|[\s(,])(?:round|mod|rem)\(/u },
  { feature: 'css-value:anchor', minChrome: 125, value: /\banchor(?:-size)?\(/u },
  { feature: 'css-value:overflow-clip', minChrome: 90, prop: /^overflow(?:-[xy])?$/u, value: /^clip$/u },
  { feature: 'css-prop:individual-transform', minChrome: 104, prop: /^(?:translate|scale|rotate)$/u },
  { feature: 'css-prop:container', minChrome: 105, prop: /^container(?:-type|-name)?$/u },
  { feature: 'css-prop:logical-radius', minChrome: 89, prop: /^border-(?:start|end)-(?:start|end)-radius$/u },
  { feature: 'css-prop:scrollbar-width', minChrome: 121, prop: /^scrollbar-width$/u },
  { feature: 'css-prop:scrollbar-color', minChrome: 121, prop: /^scrollbar-color$/u },
  { feature: 'css-prop:scrollbar-gutter', minChrome: 94, prop: /^scrollbar-gutter$/u },
  { feature: 'css-prop:text-wrap', minChrome: 114, prop: /^text-wrap(?:-mode|-style)?$/u },
  { feature: 'css-prop:text-decoration-thickness', minChrome: 89, prop: /^text-decoration-thickness$/u },
  { feature: 'css-prop:accent-color', minChrome: 93, prop: /^accent-color$/u },
  { feature: 'css-prop:field-sizing', minChrome: 123, prop: /^field-sizing$/u },
  { feature: 'css-prop:interpolate-size', minChrome: 129, prop: /^interpolate-size$/u },
  { feature: 'css-sel:has', minChrome: 105, selector: /:has\(/u },
  { feature: 'css-sel:dir', minChrome: 120, selector: /:dir\(/u },
  { feature: 'css-sel:file-selector-button', minChrome: 89, selector: /::file-selector-button/u },
  { feature: 'css-sel:user-valid', minChrome: 119, selector: /:user-(?:in)?valid/u },
  { feature: 'css-sel:popover-open', minChrome: 114, selector: /:popover-open/u },
  { feature: 'css-sel:modal', minChrome: 105, selector: /:modal\b/u },
  { feature: 'css-sel:nesting', minChrome: 112, selector: /&/u },
  { feature: 'css-media:range-syntax', minChrome: 104, media: /\(\s*(?:[a-z-]+\s*[<>]=?|[\d.]+[a-z]*\s*[<>]=?)/u },
  { feature: 'css-media:prefers-contrast', minChrome: 96, media: /prefers-contrast/u },
]

const isAllowed = (feature: string) => ALLOWED.find((a) => a.feature === feature)

function supportsGuard(node: ChildNode, token: RegExp | undefined): boolean {
  if (!token) return false
  for (let p: Container | undefined = node.parent; p; p = (p as ChildNode).parent) {
    if (p.type === 'atrule' && (p as AtRule).name === 'supports' && token.test((p as AtRule).params)) return true
    if (p.type === 'root') break
  }
  return false
}

function hasFallback(decl: Declaration, check: CssCheck): boolean {
  for (let prev = decl.prev(); prev; prev = prev.prev()) {
    if (prev.type !== 'decl' || prev.prop !== decl.prop) continue
    return (
      !CSS_CHECKS.some((c) => c.value?.test(prev.value) && (!c.prop || c.prop.test(prev.prop))) &&
      check.value !== undefined
    )
  }
  return false
}

export function scanCss(css: string, file: string): Finding[] {
  const out: Finding[] = []
  const root = postcss.parse(css, { from: file })
  const add = (node: ChildNode, check: CssCheck, detail: string) => {
    let status: Finding['status'] = 'unsupported'
    let reason: string | undefined
    const allowed = isAllowed(check.feature)
    if (supportsGuard(node, check.supportsToken)) status = 'guarded'
    else if (node.type === 'decl' && hasFallback(node, check)) status = 'fallback'
    else if (allowed) {
      status = 'allowed'
      reason = allowed.reason
    }
    out.push({
      file,
      kind: 'css',
      feature: check.feature,
      minChrome: check.minChrome,
      detail: detail.slice(0, 160),
      status,
      ...(reason ? { reason } : {}),
    })
  }
  root.walk((node) => {
    if (node.type === 'atrule') {
      for (const c of CSS_CHECKS) if (c.atRule?.test(node.name)) add(node, c, `@${node.name} ${node.params}`)
      if (node.name === 'media')
        for (const c of CSS_CHECKS) if (c.media?.test(node.params)) add(node, c, `@media ${node.params}`)
    } else if (node.type === 'rule') {
      const rule = node
      if (rule.parent?.type === 'rule')
        add(node, CSS_CHECKS.find((c) => c.feature === 'css-sel:nesting') as CssCheck, `nested rule ${rule.selector}`)
      for (const c of CSS_CHECKS) if (c.selector?.test(rule.selector)) add(node, c, rule.selector)
    } else if (node.type === 'decl') {
      for (const c of CSS_CHECKS) {
        if (c.prop && !c.prop.test(node.prop)) continue
        if (c.value && !c.value.test(node.value)) continue
        if (!c.prop && !c.value) continue
        add(node, c, `${node.prop}: ${node.value}`)
      }
    }
  })
  return out
}

// ---------------------------------------------------------------------------------------------------- JS

const API_NAMES = new Set(Object.keys(API_POLYFILLS))

export function scanJs(
  code: string,
  file: string,
  polyfills: readonly string[] = MODERN_POLYFILLS,
  apiCheck = true,
): Finding[] {
  const out: Finding[] = []
  const push = (
    feature: string,
    minChrome: number,
    detail: string,
    status: Finding['status'] = 'unsupported',
    reason?: string,
  ) =>
    out.push({
      file,
      kind: 'js',
      feature,
      minChrome,
      detail: detail.slice(0, 160),
      status,
      ...(reason ? { reason } : {}),
    })
  let ast: acorn.Program
  try {
    // ES2022 کامل است مگر موارد پایین؛ نحو ES2023+ (مثل پرچم v در regex) همین‌جا شکست می‌خورد
    ast = acorn.parse(code, { ecmaVersion: 2022, sourceType: 'module', allowHashBang: true })
  } catch (e) {
    push('js-syntax:beyond-es2022', 999, e instanceof Error ? e.message : String(e))
    return out
  }
  const snippet = (n: acorn.Node) => code.slice(n.start, Math.min(n.end, n.start + 80))
  walk.ancestor(ast, {
    StaticBlock(node) {
      push('js-syntax:class-static-block', 94, snippet(node))
    },
    AwaitExpression(node, _state, ancestors) {
      const inFunction = ancestors.some((a) => a.type.includes('Function') || a.type === 'ArrowFunctionExpression')
      if (!inFunction) push('js-syntax:top-level-await', 89, snippet(node))
    },
    ForOfStatement(node, _state, ancestors) {
      const inFunction = ancestors.some((a) => a.type.includes('Function'))
      if (node.await && !inFunction) push('js-syntax:top-level-await', 89, snippet(node))
    },
    BinaryExpression(node) {
      const n = node
      if (n.operator === 'in' && n.left.type === 'PrivateIdentifier') push('js-syntax:private-in', 91, snippet(node))
    },
    Literal(node) {
      const regex = (node as acorn.Literal & { regex?: { flags: string } }).regex
      if (regex?.flags.includes('d')) push('js-syntax:regexp-d-flag', 90, snippet(node))
    },
    ImportExpression(node) {
      if ((node as acorn.ImportExpression & { options?: unknown }).options)
        push('js-syntax:import-attributes', 123, snippet(node))
    },
    MemberExpression(node) {
      const n = node
      const name =
        !n.computed && n.property.type === 'Identifier'
          ? n.property.name
          : n.computed && n.property.type === 'Literal' && typeof n.property.value === 'string'
            ? n.property.value
            : null
      if (name && API_NAMES.has(name)) apiHit(name, snippet(node))
    },
    Identifier(node, _state, ancestors) {
      const n = node
      if (n.name !== 'structuredClone') return
      const parent = ancestors[ancestors.length - 2]
      if (parent?.type === 'MemberExpression' && parent.property === node) return
      apiHit('structuredClone', snippet(node))
    },
  })
  function apiHit(name: string, detail: string) {
    const api = API_POLYFILLS[name]
    if (!apiCheck || !api || api.minChrome <= TARGET_CHROME) return
    const covered = api.polyfills.every((p) => polyfills.includes(p))
    push(`js-api:${name}`, api.minChrome, detail, covered ? 'polyfilled' : 'unsupported')
  }
  return out
}

// ---------------------------------------------------------------------------------------------------- dist

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name)
    return statSync(path).isDirectory() ? files(path) : [path]
  })
}

export interface ScanReport {
  target: string
  dist: string
  files: { css: number; js: number; html: number }
  polyfills: readonly string[]
  findings: Finding[]
  summary: Record<Finding['status'], number>
  ok: boolean
}

export function scanDist(distDir: string, polyfills: readonly string[] = MODERN_POLYFILLS): ScanReport {
  const all = files(distDir)
  const findings: Finding[] = []
  const counts = { css: 0, js: 0, html: 0 }
  for (const path of all) {
    const rel = relative(distDir, path)
    if (path.endsWith('.css')) {
      counts.css++
      findings.push(...scanCss(readFileSync(path, 'utf8'), rel))
    } else if (path.endsWith('.js')) {
      counts.js++
      // chunk خود polyfillها (core-js) هر API را پیش از استفاده feature-detect می‌کند؛ فقط نحو آن سنجیده می‌شود
      const isPolyfillChunk = /(?:^|\/)polyfills-[\w-]+\.js$/u.test(rel)
      findings.push(...scanJs(readFileSync(path, 'utf8'), rel, polyfills, !isPolyfillChunk))
    } else if (path.endsWith('.html')) {
      counts.html++
      const html = readFileSync(path, 'utf8')
      const inline = [...html.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/gu)].filter(
        (m) => (m[1] ?? '').trim() !== '',
      )
      for (const m of inline)
        findings.push({
          file: rel,
          kind: 'html',
          feature: 'html:inline-script',
          minChrome: 0,
          detail: m[0].slice(0, 120),
          status: 'unsupported',
          reason: 'CSP script-src self',
        })
      if (polyfills.length > 0) {
        const scripts = [...html.matchAll(/<script[^>]*\bsrc="([^"]+)"/gu)].map((m) => m[1] ?? '')
        const poly = scripts.findIndex((s) => /polyfills/u.test(s))
        const entry = scripts.findIndex((s) => /index-/u.test(s))
        if (poly < 0 || entry < 0 || poly > entry) {
          findings.push({
            file: rel,
            kind: 'html',
            feature: 'html:polyfills-before-entry',
            minChrome: 0,
            detail: scripts.join(' '),
            status: 'unsupported',
          })
        }
      }
    }
  }
  const summary = { unsupported: 0, guarded: 0, fallback: 0, polyfilled: 0, allowed: 0 }
  for (const f of findings) summary[f.status]++
  return {
    target: `chrome ${String(TARGET_CHROME)}`,
    dist: distDir,
    files: counts,
    polyfills,
    findings,
    summary,
    ok: summary.unsupported === 0,
  }
}

function main(argv: string[]): number {
  const dist = resolve(argv[0] ?? 'dist')
  const reportIndex = argv.indexOf('--report')
  const reportPath = resolve(reportIndex >= 0 ? (argv[reportIndex + 1] ?? '') : 'test-results/compat-chrome88.json')
  const report = scanDist(dist)
  mkdirSync(dirname(reportPath), { recursive: true })
  writeFileSync(reportPath, `${JSON.stringify(report, null, 2)}\n`)
  const bad = report.findings.filter((f) => f.status === 'unsupported')
  process.stdout.write(
    `chrome88 compat scan: ${String(report.files.css)} css, ${String(report.files.js)} js, ${String(report.files.html)} html; ` +
      `unsupported=${String(report.summary.unsupported)} guarded=${String(report.summary.guarded)} fallback=${String(report.summary.fallback)} ` +
      `polyfilled=${String(report.summary.polyfilled)} allowed=${String(report.summary.allowed)} → ${relative(process.cwd(), reportPath)}\n`,
  )
  for (const f of bad) process.stderr.write(`  ✗ ${f.file}: ${f.feature} (Chrome ${String(f.minChrome)}) ${f.detail}\n`)
  return report.ok ? 0 : 1
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  process.exitCode = main(process.argv.slice(2))
}

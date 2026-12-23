/**
 * اسکنر سازگاری Chromium 88 برای build ردهٔ B صندوق (spike R-01، ADR 0005؛ ۰۱ §۵-۲۳-۷).
 *
 * هر فایل CSS و JS خروجی را تجزیه می‌کند و قابلیت‌های پس از ۸۸ را که می‌شناسد (`features.ts` از دادهٔ MDN، به‌اضافهٔ
 * جدول‌های همین فایل) گزارش می‌کند؛ اگر حتی یک یافتهٔ پوشش‌نیافته بماند، کد خروج ۱ است و `pnpm -r build` می‌شکند.
 * یافته پوشش‌یافته است فقط اگر:
 *  - CSS: درون `@supports` باشد که ۸۸ حتماً اجرایش نمی‌کند (`supports.ts` خود شرط را ارزیابی می‌کند)، یا اعلانِ پیشین
 *    همان ویژگی جایگزین سازگار داشته باشد (۸۸ اعلان نامعتبر را دور می‌اندازد و جایگزین را نگه می‌دارد؛ جز اعلان
 *    دارای `var()` که هنگام تجزیه معتبر است و جایگزین را از کار می‌اندازد)، یا همان ویژگی با `-webkit-` کنارش باشد؛
 *  - JS (API): polyfill همان API در `compat/polyfills.ts` و در فهرست `MODERN_POLYFILLS` باشد، یا کد پیش از استفاده
 *    بودنش را آزموده باشد (`if ('x' in document)`، `a.x && a.x()`، `typeof`)؛
 *  - یا در `ALLOWED` با دلیل صریح آمده باشد.
 *
 * حد این اسکن: تحلیل ایستا نوع شیء را نمی‌داند. ویژگی خواندنی تازهٔ یک شیء دلخواه (`el.inert`)، گزینهٔ تازهٔ یک متد
 * قدیمی و نامی که در زمان اجرا ساخته شود دیده نمی‌شود؛ آن‌ها با آزمون مرورگر گرفته می‌شوند (ADR 0005).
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
import {
  LATE_CSS_AT_RULES,
  LATE_CSS_MEDIA,
  LATE_CSS_PROPERTIES,
  LATE_CSS_PSEUDOS,
  LATE_GLOBALS,
  LATE_METHODS,
  LATE_STATICS,
  TARGET_CHROME,
  cssPropertyIn88,
} from './features.ts'
import { evaluateSupports, type Supports } from './supports.ts'

export { TARGET_CHROME }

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
}

/**
 * مقدارها، و ویژگی‌ها و selectorهایی که نام گروهی دارند. هر ویژگی، at-rule، شبه‌کلاس و قابلیت media دیگر از دادهٔ MDN
 * می‌آید (`lateFeature`).
 */
const CSS_CHECKS: readonly CssCheck[] = [
  { feature: 'css-value:color-mix', minChrome: 111, value: /\bcolor-mix\(/iu },
  { feature: 'css-value:oklch-oklab-lab-lch', minChrome: 111, value: /\b(?:oklch|oklab|lab|lch)\(/iu },
  { feature: 'css-value:hwb', minChrome: 101, value: /\bhwb\(/iu },
  {
    feature: 'css-value:color-function',
    minChrome: 111,
    value: /\bcolor\(\s*(?:display-p3|srgb|rec2020|a98-rgb|prophoto-rgb|xyz)/iu,
  },
  {
    feature: 'css-value:relative-color',
    minChrome: 119,
    value: /\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(\s*from\s/iu,
  },
  { feature: 'css-value:light-dark', minChrome: 123, value: /\blight-dark\(/iu },
  { feature: 'css-value:contrast-color', minChrome: 147, value: /\bcontrast-color\(/iu },
  {
    feature: 'css-value:gradient-interpolation',
    minChrome: 111,
    value: /gradient\([^,()]*\bin\s+(?:srgb|oklab|oklch|lab|lch|hsl|hwb|xyz|display-p3)/iu,
  },
  { feature: 'css-value:calc-infinity', minChrome: 99, value: /\binfinity\b/iu },
  { feature: 'css-value:calc-size', minChrome: 129, value: /\bcalc-size\(/iu },
  { feature: 'css-value:viewport-units-dsl', minChrome: 108, value: /\d(?:[dsl]?v[ib]|[dsl]v(?:h|w|min|max))\b/iu },
  { feature: 'css-value:container-units', minChrome: 105, value: /\d(?:cq(?:w|h|i|b|min|max))\b/iu },
  { feature: 'css-value:lh-unit', minChrome: 109, value: /\dr?lh\b/iu },
  { feature: 'css-value:font-units', minChrome: 106, value: /\d(?:r?cap|rch|rex|r?ic)\b/iu },
  { feature: 'css-value:trigonometric', minChrome: 111, value: /(?:^|[\s(,*/+-])(?:sin|cos|tan|asin|acos|atan2?)\(/iu },
  { feature: 'css-value:exponential', minChrome: 120, value: /(?:^|[\s(,*/+-])(?:pow|sqrt|hypot|log|exp)\(/iu },
  { feature: 'css-value:math-round-mod-rem', minChrome: 125, value: /(?:^|[\s(,*/+-])(?:round|mod|rem)\(/iu },
  { feature: 'css-value:abs-sign', minChrome: 138, value: /(?:^|[\s(,*/+-])(?:abs|sign)\(/iu },
  { feature: 'css-value:sibling', minChrome: 138, value: /\bsibling-(?:index|count)\(/iu },
  { feature: 'css-value:if', minChrome: 137, value: /(?:^|[\s(,])if\(/iu },
  { feature: 'css-value:linear-easing', minChrome: 113, value: /(?:^|[\s,])linear\(/iu },
  { feature: 'css-value:image-set', minChrome: 113, value: /(?:^|[\s,(])image-set\(/iu },
  { feature: 'css-value:anchor', minChrome: 125, value: /\banchor(?:-size)?\(/iu },
  { feature: 'css-value:revert-layer', minChrome: 99, value: /\brevert-(?:layer|rule)\b/iu },
  {
    feature: 'css-value:basic-shape-rect-xywh',
    minChrome: 119,
    prop: /^(?:clip-path|offset-path|shape-outside)$/u,
    value: /\b(?:rect|xywh|shape)\(/iu,
  },
  {
    feature: 'css-value:overflow-clip',
    minChrome: 90,
    prop: /^overflow(?:-[xy])?$/u,
    value: /(?:^|\s)clip(?:\s|$)/iu,
  },
  {
    feature: 'css-value:subgrid',
    minChrome: 117,
    prop: /^grid(?:-template(?:-rows|-columns)?)?$/u,
    value: /(?:^|[\s/])subgrid\b/iu,
  },
  {
    feature: 'css-value:size-stretch',
    minChrome: 138,
    prop: /^(?:(?:min|max)-)?(?:width|height|inline-size|block-size)$/u,
    value: /^stretch$/iu,
  },
  {
    feature: 'css-value:align-safe-unsafe',
    minChrome: 115,
    prop: /^(?:align|justify|place)-(?:items|self|content)$/u,
    value: /(?:^|\s)(?:un)?safe\s/iu,
  },
  {
    feature: 'css-value:flex-basis-content',
    minChrome: 94,
    prop: /^flex(?:-basis)?$/u,
    value: /(?:^|\s)(?:content|(?:min|max|fit)-content)(?:\s|$)/iu,
  },
  {
    feature: 'css-value:float-clear-logical',
    minChrome: 118,
    prop: /^(?:float|clear)$/u,
    value: /^inline-(?:start|end)$/iu,
  },
  {
    feature: 'css-value:background-clip-text',
    minChrome: 120,
    prop: /^background(?:-clip)?$/u,
    value: /(?:^|[\s,])(?:text|border-area)(?:[\s,]|$)/iu,
  },
  { feature: 'css-value:plus-lighter', minChrome: 100, prop: /^mix-blend-mode$/u, value: /^plus-lighter$/iu },
  {
    feature: 'css-value:display-multi-keyword',
    minChrome: 115,
    prop: /^display$/u,
    value: /^(?:block|inline|run-in)\s|\s(?:block|inline)$/iu,
  },
  {
    feature: 'css-value:white-space-new',
    minChrome: 114,
    prop: /^white-space$/u,
    value: /(?:^|\s)(?:collapse|preserve|preserve-breaks|wrap)(?:\s|$)/iu,
  },
  { feature: 'css-prop:individual-transform', minChrome: 104, prop: /^(?:translate|scale|rotate)$/u },
  { feature: 'css-prop:container', minChrome: 105, prop: /^container(?:-type|-name)?$/u },
  { feature: 'css-prop:logical-radius', minChrome: 89, prop: /^border-(?:start|end)-(?:start|end)-radius$/u },
  { feature: 'css-prop:text-wrap', minChrome: 114, prop: /^text-wrap(?:-mode|-style)?$/u },
  { feature: 'css-sel:nesting', minChrome: 112, selector: /&/u },
  { feature: 'css-media:range-syntax', minChrome: 104, media: /\(\s*(?:[a-z-]+\s*[<>]=?|[\d.]+[a-z]*\s*[<>]=?)/iu },
]

/** یافته‌های یک اعلان: مقدارها و گروه‌های بالا، و وگرنه خود ویژگی از دادهٔ MDN */
function declChecks(prop: string, value: string): CssCheck[] {
  const name = prop.toLowerCase()
  const hits = CSS_CHECKS.filter(
    (c) => (c.prop ?? c.value) !== undefined && (!c.prop || c.prop.test(name)) && (!c.value || c.value.test(value)),
  )
  const minChrome = LATE_CSS_PROPERTIES.get(name)
  if (minChrome !== undefined && !hits.some((c) => c.prop && !c.value))
    hits.push({ feature: `css-prop:${name}`, minChrome, prop: /./u })
  return hits
}

const PSEUDO = /::?([a-z][a-z-]*)/giu

function selectorChecks(selector: string): CssCheck[] {
  const bare = selector.replace(/\\./gu, '').replace(/\[[^\]]*\]/gu, '')
  const hits = CSS_CHECKS.filter((c) => c.selector?.test(bare))
  for (const name of new Set([...bare.matchAll(PSEUDO)].map((m) => (m[1] ?? '').toLowerCase()))) {
    const minChrome = LATE_CSS_PSEUDOS.get(name)
    if (minChrome !== undefined) hits.push({ feature: `css-sel:${name}`, minChrome })
  }
  return hits
}

function mediaChecks(params: string): CssCheck[] {
  const hits = CSS_CHECKS.filter((c) => c.media?.test(params))
  for (const m of new Set([...params.matchAll(/\(\s*([a-z-]+)/giu)].map((x) => (x[1] ?? '').toLowerCase()))) {
    const minChrome = LATE_CSS_MEDIA.get(m)
    if (minChrome !== undefined) hits.push({ feature: `css-media:${m}`, minChrome })
  }
  return hits
}

const supportsCache = new Map<string, Supports>()

/** ۸۸ محتوای این `@supports` را اجرا می‌کند؟ */
function supportsIn88(params: string): Supports {
  let result = supportsCache.get(params)
  if (result === undefined) {
    result = evaluateSupports(params, {
      declaration: (prop, value) => (declChecks(prop, value).length > 0 ? false : cssPropertyIn88(prop)),
      selector: (selector) => selectorChecks(selector).length === 0,
    })
    supportsCache.set(params, result)
  }
  return result
}

const isAllowed = (feature: string) => ALLOWED.find((a) => a.feature === feature)

function supportsGuard(node: ChildNode): boolean {
  for (let p: Container | undefined = node.parent; p && p.type !== 'root'; p = (p as ChildNode).parent) {
    if (p.type !== 'atrule' || (p as AtRule).name.toLowerCase() !== 'supports') continue
    const result = supportsIn88((p as AtRule).params)
    if (result === 'skipped' || result === 'invalid') return true
  }
  return false
}

function hasFallback(decl: Declaration, check: CssCheck): boolean {
  if (!check.value) {
    // ویژگی تازه: همان ویژگی با -webkit- در همین قاعده، با مقداری که ۸۸ دارد
    const prefixed = `-webkit-${decl.prop.toLowerCase()}`
    return (
      cssPropertyIn88(prefixed) === true &&
      (decl.parent?.nodes.some(
        (n) => n.type === 'decl' && n.prop.toLowerCase() === prefixed && declChecks(n.prop, n.value).length === 0,
      ) ??
        false)
    )
  }
  // اعلان دارای var() هنگام تجزیه همیشه معتبر است: جایگزین را کنار می‌زند و بعد نامعتبر از آب درمی‌آید
  if (/\bvar\(/iu.test(decl.value)) return false
  for (let prev = decl.prev(); prev; prev = prev.prev()) {
    if (prev.type !== 'decl' || prev.prop.toLowerCase() !== decl.prop.toLowerCase()) continue
    if (declChecks(prev.prop, prev.value).length === 0) return true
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
    if (supportsGuard(node)) status = 'guarded'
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
      const name = node.name.toLowerCase()
      const minChrome = LATE_CSS_AT_RULES.get(name)
      if (minChrome !== undefined) add(node, { feature: `css-at:${name}`, minChrome }, `@${node.name} ${node.params}`)
      if (name === 'media') for (const c of mediaChecks(node.params)) add(node, c, `@media ${node.params}`)
    } else if (node.type === 'rule') {
      if (node.parent?.type === 'rule' && !node.selector.includes('&'))
        add(node, { feature: 'css-sel:nesting', minChrome: 112 }, `nested rule ${node.selector}`)
      // نام گام‌های @keyframes و مانند آن selector نیست
      if (node.parent?.type === 'atrule' && /keyframes$/iu.test((node.parent as AtRule).name)) return
      for (const c of selectorChecks(node.selector)) add(node, c, node.selector)
    } else if (node.type === 'decl') {
      for (const c of declChecks(node.prop, node.value)) add(node, c, `${node.prop}: ${node.value}`)
    }
  })
  return out
}

// ---------------------------------------------------------------------------------------------------- JS

type Parent = acorn.AnyNode

/** رشتهٔ ثابت؛ minifier آن را به شکل قالب بی‌متغیر (`` `x` ``) هم می‌نویسد */
function stringOf(n: acorn.AnyNode): string | null {
  if (n.type === 'Literal') return typeof n.value === 'string' ? n.value : null
  if (n.type === 'TemplateLiteral' && n.expressions.length === 0) return n.quasis[0]?.value.cooked ?? null
  return null
}

/** نام عضو: `a.b`، `a['b']` و `a?.b` */
function memberOf(n: acorn.MemberExpression): string | null {
  if (!n.computed) return n.property.type === 'Identifier' ? n.property.name : null
  return stringOf(n.property)
}

/** نام سراسری یک عبارت: `AbortSignal`، `window.AbortSignal`، `Array.prototype` → `Array` */
function holderOf(n: acorn.AnyNode | null | undefined): string | null {
  if (n?.type === 'Identifier') return n.name
  if (n?.type === 'ChainExpression') return holderOf(n.expression)
  if (n?.type !== 'MemberExpression') return null
  const object = holderOf(n.object)
  const name = memberOf(n)
  if (name === 'prototype') return object
  return object !== null && /^(?:window|self|globalThis)$/u.test(object) ? name : null
}

/** آیا درستی (`when`) شرط `test` نشان می‌دهد `name` در مرورگر هست؟ */
function proves(test: acorn.AnyNode, name: string, when: boolean): boolean {
  const n = test
  if (n.type === 'LogicalExpression' && n.operator !== '??') {
    const l = proves(n.left, name, when)
    const r = proves(n.right, name, when)
    return (n.operator === '&&') === when ? l || r : l && r
  }
  if (n.type === 'UnaryExpression' && n.operator === '!') return proves(n.argument, name, !when)
  if (n.type === 'ParenthesizedExpression' || n.type === 'ChainExpression') return proves(n.expression, name, when)
  if (n.type === 'MemberExpression') return when && memberOf(n) === name
  if (n.type === 'Identifier') return when && n.name === name
  if (n.type !== 'BinaryExpression') return false
  if (n.operator === 'in') return when && stringOf(n.left) === name
  // typeof x === 'function'، typeof x !== 'undefined' و شکل فشردهٔ آن: typeof x < 'u'
  const { left, right, operator } = n
  if (left.type !== 'UnaryExpression' || left.operator !== 'typeof') return false
  const type = stringOf(right)
  if (type === null) return false
  if (!proves(left.argument, name, true)) return false
  const absent = type === 'undefined' || type === 'u'
  if (operator === '===' || operator === '==') return when !== absent
  if (operator === '!==' || operator === '!=') return absent && when
  return type === 'u' && (operator === '<' ? when : operator === '>' && !when)
}

const exits = (s: acorn.Statement): boolean =>
  s.type === 'ReturnStatement' ||
  s.type === 'ThrowStatement' ||
  (s.type === 'BlockStatement' && s.body.length > 0 && exits(s.body[s.body.length - 1] as acorn.Statement))

/** استفاده‌ای که کد پیش از آن، بودن `name` را آزموده است، یا خودش همان آزمون است */
function featureDetected(ancestors: readonly Parent[], name: string): boolean {
  const node = ancestors[ancestors.length - 1] as Parent
  const parent = ancestors[ancestors.length - 2]
  if (parent?.type === 'UnaryExpression' && parent.operator === 'typeof') return true
  // x.name?.()
  if (parent?.type === 'CallExpression' && parent.callee === (node as acorn.Node) && parent.optional) return true
  for (let i = ancestors.length - 2; i >= 0; i--) {
    const up = ancestors[i] as Parent
    const child = ancestors[i + 1] as acorn.Node
    if (up.type === 'IfStatement' || up.type === 'ConditionalExpression') {
      // خود آزمون: فقط خواندن نام (صدا زدنش نه)
      if (up.test === child && proves(up.test, name, true) !== proves(up.test, name, false))
        return !(parent?.type === 'CallExpression' && parent.callee === (node as acorn.Node))
      if (up.consequent === child && proves(up.test, name, true)) return true
      if (up.alternate === child && proves(up.test, name, false)) return true
    } else if (up.type === 'LogicalExpression') {
      if (up.right === child && proves(up.left, name, up.operator === '&&')) return true
      if (up.left === child && child === node) return true
    } else if (up.type === 'BlockStatement' || up.type === 'Program') {
      for (const s of up.body) {
        if (s === child) break
        if (s.type === 'IfStatement' && !s.alternate && exits(s.consequent) && proves(s.test, name, false)) return true
      }
    }
  }
  return false
}

const isDateFormatNew = (n: acorn.AnyNode | null | undefined): boolean =>
  (n?.type === 'NewExpression' || n?.type === 'CallExpression') &&
  n.callee.type === 'MemberExpression' &&
  memberOf(n.callee) === 'DateTimeFormat'

/** نام‌هایی که خود کد تعریف می‌کند: متد و کلید شیء، عضو کلاس و انتساب `x.name = …`؛ صدا زدنشان API مرورگر نیست */
export function definedNames(ast: acorn.Program): {
  bindings: Set<string>
  members: Set<string>
  /** متغیرهایی که `new Intl.DateTimeFormat(…)` نگه می‌دارند */
  dateFormats: Set<string>
} {
  const bindings = new Set<string>()
  const members = new Set<string>()
  const dateFormats = new Set<string>()
  const key = (k: acorn.AnyNode, computed: boolean) => {
    if (!computed && k.type === 'Identifier') members.add(k.name)
    else {
      const s = stringOf(k)
      if (s !== null) members.add(s)
    }
  }
  const bind = (p: acorn.AnyNode | null | undefined): void => {
    if (!p) return
    if (p.type === 'Identifier') bindings.add(p.name)
    else if (p.type === 'ObjectPattern')
      for (const x of p.properties) bind(x.type === 'Property' ? x.value : x.argument)
    else if (p.type === 'ArrayPattern') for (const x of p.elements) bind(x)
    else if (p.type === 'AssignmentPattern') bind(p.left)
    else if (p.type === 'RestElement') bind(p.argument)
  }
  const fn = (n: acorn.Function) => {
    bind(n.id)
    for (const p of n.params) bind(p)
  }
  walk.full(ast, (node) => {
    const n = node
    if (n.type === 'ObjectExpression') for (const p of n.properties) if (p.type === 'Property') key(p.key, p.computed)
    if (n.type === 'MethodDefinition' || n.type === 'PropertyDefinition') key(n.key, n.computed)
    if (n.type === 'AssignmentExpression' && n.left.type === 'MemberExpression') {
      const name = memberOf(n.left)
      if (name) members.add(name)
    }
    if (n.type === 'VariableDeclarator' && n.id.type === 'Identifier' && isDateFormatNew(n.init))
      dateFormats.add(n.id.name)
    if (n.type === 'VariableDeclarator') bind(n.id)
    if (n.type === 'FunctionDeclaration' || n.type === 'FunctionExpression' || n.type === 'ArrowFunctionExpression')
      fn(n)
    if (n.type === 'ClassDeclaration' || n.type === 'ClassExpression') bind(n.id)
    if (n.type === 'CatchClause') bind(n.param)
    if (n.type === 'ImportDeclaration') for (const s of n.specifiers) bindings.add(s.local.name)
  })
  return { bindings, members, dateFormats }
}

const hasCause = (args: readonly acorn.AnyNode[]): boolean =>
  args
    .slice(1)
    .some(
      (a) =>
        a.type === 'ObjectExpression' &&
        a.properties.some(
          (p) =>
            p.type === 'Property' &&
            ((p.key.type === 'Identifier' && !p.computed && p.key.name === 'cause') ||
              (p.key.type === 'Literal' && p.key.value === 'cause')),
        ),
    )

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
  const own = definedNames(ast)

  /** کمینهٔ نسخهٔ یک عضو، یا null اگر ۸۸ آن را دارد یا نمی‌توان گفت API مرورگر است */
  function lateMember(holder: string | null, name: string, called: boolean): { feature: string; v: number } | null {
    const known = Object.hasOwn(API_POLYFILLS, name) ? API_POLYFILLS[name] : undefined
    if (known) return { feature: name, v: known.minChrome }
    const onHolder = holder !== null && !own.bindings.has(holder) ? LATE_STATICS.get(holder)?.get(name) : undefined
    if (onHolder !== undefined) return { feature: `${holder ?? ''}.${name}`, v: onHolder }
    const method = called && !own.members.has(name) ? LATE_METHODS.get(name) : undefined
    return method === undefined ? null : { feature: name, v: method }
  }
  /** متدهای تازه‌ای که نامشان جای دیگری در ۸۸ هست یا زیادی عمومی است: با شکل فراخوانی جدا می‌شوند */
  function sharedName(name: string, receiver: acorn.AnyNode, argumentCount: number): number | null {
    // Array.prototype.with(index, value)
    if (name === 'with') return argumentCount === 2 && !own.members.has('with') ? 110 : null
    // navigator.storage.getDirectory()؛ FileSystemDirectoryEntry.getDirectory مسیر می‌گیرد (WebView: ۱۰۹)
    if (name === 'getDirectory') return argumentCount === 0 && !own.members.has(name) ? 109 : null
    // Intl.NumberFormat؛ DateTimeFormat آن را از ۷۶ دارد
    if (name === 'formatRange' || name === 'formatRangeToParts') return isDateFormat(receiver) ? null : 106
    return null
  }
  function isDateFormat(n: acorn.AnyNode): boolean {
    return n.type === 'Identifier' ? own.dateFormats.has(n.name) : isDateFormatNew(n)
  }
  function api(feature: string, minChrome: number, name: string, node: acorn.Node, ancestors: readonly Parent[]) {
    if (!apiCheck || minChrome <= TARGET_CHROME) return
    const needed = Object.hasOwn(API_POLYFILLS, name) ? API_POLYFILLS[name]?.polyfills : undefined
    const allowed = isAllowed(`js-api:${feature}`)
    if (needed?.every((p) => polyfills.includes(p))) push(`js-api:${feature}`, minChrome, snippet(node), 'polyfilled')
    else if (featureDetected(ancestors, name)) push(`js-api:${feature}`, minChrome, snippet(node), 'guarded')
    else if (allowed) push(`js-api:${feature}`, minChrome, snippet(node), 'allowed', allowed.reason)
    else push(`js-api:${feature}`, minChrome, snippet(node))
  }
  /** `const { hasOwn } = Object` و `({ randomUUID } = crypto)` */
  function destructured(pattern: acorn.AnyNode, from: acorn.AnyNode | null | undefined, ancestors: readonly Parent[]) {
    if (pattern.type !== 'ObjectPattern' || !from) return
    const holder = holderOf(from)
    const global =
      holder !== null &&
      !own.bindings.has(holder) &&
      /^[A-Z]|^(?:crypto|navigator|document|window|self|globalThis|screen|performance)$/u.test(holder)
    if (!global) return
    for (const p of pattern.properties) {
      if (p.type !== 'Property' || p.computed) continue
      const name = p.key.type === 'Identifier' ? p.key.name : p.key.type === 'Literal' ? String(p.key.value) : ''
      const hit = lateMember(holder, name, false)
      if (hit) api(hit.feature, hit.v, name, p, ancestors)
    }
  }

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
    MemberExpression(node, _state, ancestors) {
      const name = memberOf(node)
      if (!name) return
      const parents = ancestors
      const parent = parents[parents.length - 2]
      const called = parent?.type === 'CallExpression' && parent.callee === node
      const shared = called ? sharedName(name, node.object, parent.arguments.length) : null
      if (shared !== null) {
        api(name, shared, name, node, parents)
        return
      }
      const hit = lateMember(holderOf(node.object), name, called)
      if (hit) api(hit.feature, hit.v, name, node, parents)
    },
    Identifier(node, _state, ancestors) {
      // acorn-walk نام عضو غیرمحاسبه‌ای و کلید شیء را Identifier نمی‌شمارد؛ این‌جا فقط ارجاع به متغیر می‌آید
      if (own.bindings.has(node.name)) return
      const v = LATE_GLOBALS.get(node.name)
      if (v !== undefined) api(node.name, v, node.name, node, ancestors)
    },
    VariableDeclarator(node, _state, ancestors) {
      destructured(node.id, node.init, ancestors)
    },
    AssignmentExpression(node, _state, ancestors) {
      destructured(node.left, node.right, ancestors)
    },
    NewExpression(node, _state, ancestors) {
      const callee = node.callee.type === 'Identifier' ? node.callee.name : holderOf(node.callee)
      if (/Error$/u.test(callee ?? '') && hasCause(node.arguments)) api('Error.cause', 93, 'cause', node, ancestors)
    },
    CallExpression(node, _state, ancestors) {
      const isError =
        node.callee.type === 'Super' || (node.callee.type === 'Identifier' && /Error$/u.test(node.callee.name))
      if (isError && hasCause(node.arguments)) api('Error.cause', 93, 'cause', node, ancestors)
    },
  })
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

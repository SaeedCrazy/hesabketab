/**
 * build سازگار ردهٔ B صندوق: Chromium یا WebView ≥ ۸۸ (D-27، ۰۱ §۵-۲۳-۷، spike R-01، ADR 0005).
 *
 * خروجی Tailwind 4 کمینهٔ Chrome 111 دارد. این ماژول CSS نهایی هر asset را پس از Vite بازنویسی می‌کند:
 *  ۱. postcss `hk-tw4-chrome88`: الگوهای Tailwind 4 که Lightning CSS پایین نمی‌آورد
 *     - بلوک‌های `@supports` که قابلیت نبودِ Chromium 88 را می‌آزمایند (color-mix، lab/oklch، رنگ نسبی) حذف می‌شوند
 *       (در ۸۸ هرگز اعمال نمی‌شوند و جایگزین رنگ ثابت پیش از آن‌ها هست)،
 *     - `calc(infinity * 1px)` (کمینهٔ ۱۱۶) ← `9999px`،
 *     - ویژگی‌های جدای `translate`، `scale` و `rotate` (کمینهٔ ۱۰۴) ← `transform`،
 *     - واحدهای `dvh`/`svh`/`lvh` (کمینهٔ ۱۰۸) ← اعلان جایگزین `vh` پیش از همان اعلان،
 *     - `::file-selector-button` (کمینهٔ ۸۹) از فهرست selector حذف می‌شود (وگرنه کل قاعدهٔ preflight دکمه باطل است)؛
 *  ۲. `@csstools/postcss-cascade-layers`: صاف کردن `@layer` (کمینهٔ ۹۹) با حفظ ترتیب cascade؛
 *  ۳. Lightning CSS با `targets: chrome 88`: پایین آوردن color-mix ثابت، oklch/lab، nesting، بازهٔ media و
 *     ویژگی‌های منطقی بی‌پشتیبانی.
 * درستی خروجی را `scripts/compat/scan.ts` (هر قابلیت ناسازگار ⇒ شکست build) و E2E صندوق می‌سنجند.
 */
import cascadeLayers from '@csstools/postcss-cascade-layers'
import { transform } from 'lightningcss'
import postcss, { type AtRule, type Declaration, type Plugin as PostcssPlugin, type Rule } from 'postcss'
import type { Plugin } from 'vite'

/** Lightning CSS: نسخهٔ مرورگر = major << 16 */
export const CHROME88_TARGETS = { chrome: 88 << 16 }
export const CHROME88_ESBUILD_TARGET = ['chrome88']
export const CHROME88_BROWSERSLIST = ['chrome >= 88']

const UNSUPPORTED_SUPPORTS = /color-mix|\blab\(|\blch\(|oklch|oklab|from\s+\w+\s+r\s+g\s+b/u

function convertIndividualTransform(rule: Rule): void {
  const props: Declaration[] = []
  rule.each((node) => {
    if (node.type === 'decl' && (node.prop === 'translate' || node.prop === 'scale' || node.prop === 'rotate'))
      props.push(node)
  })
  if (props.length === 0) return
  const hasTransform = rule.some((node) => node.type === 'decl' && node.prop === 'transform')
  const parts = props.map((d) => {
    const v = d.value.trim()
    if (d.prop === 'translate') {
      const [x = '0', y = '0', z] = v.split(/\s+(?![^(]*\))/u)
      return z ? `translate3d(${x}, ${y}, ${z})` : `translate(${x}, ${y})`
    }
    if (d.prop === 'scale') {
      const [x = '1', y] = v.split(/\s+(?![^(]*\))/u)
      return `scale(${x}, ${y ?? x})`
    }
    return `rotate(${v})`
  })
  if (hasTransform) {
    // هر دو در یک قاعده: ترکیب ترتیب‌دار CSS Transforms 2 (translate، rotate، scale، سپس transform)
    const transformDecl = rule.nodes.find((n): n is Declaration => n.type === 'decl' && n.prop === 'transform')
    if (transformDecl) transformDecl.value = `${parts.join(' ')} ${transformDecl.value}`
  } else {
    props[0]?.cloneBefore({ prop: 'transform', value: parts.join(' ') })
  }
  for (const d of props) d.remove()
}

export const tailwind4ToChrome88: PostcssPlugin = {
  postcssPlugin: 'hk-tw4-chrome88',
  Once(root) {
    root.walkAtRules('supports', (rule: AtRule) => {
      if (UNSUPPORTED_SUPPORTS.test(rule.params) && !/\bnot\b/u.test(rule.params)) rule.remove()
    })
    root.walkDecls((decl) => {
      if (decl.value.includes('infinity'))
        decl.value = decl.value.replace(/calc\(\s*infinity\s*\*\s*1px\s*\)/gu, '9999px')
      if (/\b\d*\.?\d+[dsl]vh\b/u.test(decl.value)) {
        const prev = decl.prev()
        const fallback = decl.value.replace(/(\d*\.?\d+)[dsl]vh\b/gu, '$1vh')
        if (!(prev?.type === 'decl' && prev.prop === decl.prop)) decl.cloneBefore({ value: fallback })
      }
    })
    root.walkRules((rule) => {
      convertIndividualTransform(rule)
      if (rule.selector.includes('::file-selector-button')) {
        const kept = rule.selectors.filter((s) => !s.includes('::file-selector-button'))
        if (kept.length === 0) rule.remove()
        else rule.selectors = kept
      }
    })
  },
}

export async function toChrome88Css(css: string, from = 'asset.css'): Promise<string> {
  const flattened = await postcss([tailwind4ToChrome88, cascadeLayers()]).process(css, { from })
  const { code } = transform({
    filename: from,
    code: Buffer.from(flattened.css),
    minify: true,
    targets: CHROME88_TARGETS,
  })
  // نوبت دوم postcss: Lightning CSS ممکن است اعلان‌هایی بسازد که گام ۱ را دوباره لازم کند (مثلاً از nesting باز شده)
  const second = await postcss([tailwind4ToChrome88]).process(Buffer.from(code).toString('utf8'), { from })
  return second.css
}

/** پلاگین Vite: هر asset سبک در bundle را برای Chromium 88 بازنویسی می‌کند */
export function chrome88Css(): Plugin {
  return {
    name: 'hk:chrome88-css',
    apply: 'build',
    enforce: 'post',
    async generateBundle(_options, bundle) {
      for (const asset of Object.values(bundle)) {
        if (asset.type === 'asset' && asset.fileName.endsWith('.css')) {
          const source = typeof asset.source === 'string' ? asset.source : Buffer.from(asset.source).toString('utf8')
          asset.source = await toChrome88Css(source, asset.fileName)
        }
      }
    },
  }
}

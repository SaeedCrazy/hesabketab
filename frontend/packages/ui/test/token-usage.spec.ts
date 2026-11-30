import { readFileSync, readdirSync, statSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

/**
 * سیاست مصرف توکن: کامپوننت‌ها و برنامه‌ها رنگ متن و پس‌زمینه را فقط از توکن‌های معنایی می‌گیرند که
 * contrast.spec.ts همهٔ جفت‌هایشان را در هر سه تم سنجیده است. طیف خام (ink، one، رنگ‌های Tailwind)، رنگ دلخواه
 * (`[#…]`) و پسوند شفافیت (`/50`، که کنتراست را می‌کاهد و در build ردهٔ B بی color-mix ساخته نمی‌شود) ممنوع‌اند.
 */
const FRONTEND = resolve(dirname(fileURLToPath(import.meta.url)), '../../..')
const ROOTS = ['packages/ui/src', 'apps/web/src', 'apps/pos/src']

function files(dir: string): string[] {
  let out: string[] = []
  let entries: string[]
  try {
    entries = readdirSync(dir)
  } catch {
    return out
  }
  for (const name of entries) {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) out = out.concat(files(path))
    else if (/\.(vue|ts)$/u.test(name)) out.push(path)
  }
  return out
}

const COLOR_PREFIX =
  '(?:text|bg|border(?:-[setbxy])?|ring|outline|fill|stroke|from|via|to|placeholder|divide|decoration|caret|accent|shadow)'
const TOKEN = new RegExp(`(?<![\\w-])(?:[\\w-]+:)*!?(${COLOR_PREFIX})-([\\w.\\[\\]#()%,/-]+)`, 'gu')

const ALLOWED: Record<string, RegExp> = {
  text: /^(xs|sm|base|lg|xl|[2-6]xl|start|end|center|justify|wrap|nowrap|balance|pretty|ellipsis|clip|\[\d+(\.\d+)?(px|rem)\]|strong|default|secondary|muted|brand|on-brand|on-danger|success|danger|warning|current|inherit)$/u,
  bg: /^(base|sunken|raised|overlay|hover|brand|brand-hover|danger|success-soft|danger-soft|warning-soft|brand-soft|neutral-soft|scrim|transparent|current|none)$/u,
  border:
    /^([setbxy]|0|2|4|8|\[\d+px\]|solid|dashed|dotted|none|collapse|separate|subtle|field|brand|danger|transparent|current)$/u,
  outline: /^(none|hidden|0|1|2|4|offset-\d|focus|solid|dashed)$/u,
  ring: /^(0|1|2|4|8|offset-\d|focus|inset)$/u,
  shadow: /^(sm|md|lg|xl|2xl|none|inner)$/u,
}

function violations(): string[] {
  const out: string[] = []
  for (const root of ROOTS) {
    for (const file of files(join(FRONTEND, root))) {
      const text = readFileSync(file, 'utf8')
      for (const m of text.matchAll(TOKEN)) {
        const prefix = (m[1] ?? '').replace(/^border-[setbxy]$/u, 'border')
        const rest = m[2] ?? ''
        const rule = ALLOWED[prefix]
        const bad =
          rest.includes('/') || /\[(#|rgb|hsl|oklch|color)/u.test(rest) || (rule !== undefined && !rule.test(rest))
        if (bad) out.push(`${relative(FRONTEND, file)}: ${m[0]}`)
      }
    }
  }
  return out
}

describe('token usage policy', () => {
  it('scans real sources', () => {
    expect(ROOTS.flatMap((r) => files(join(FRONTEND, r))).length).toBeGreaterThan(10)
  })
  it('uses only semantic, contrast-tested color tokens (no raw palette, arbitrary colors or opacity modifiers)', () => {
    expect(violations()).toEqual([])
  })
})

/**
 * ارزیابی شرط `@supports` برای Chromium 88 (CSS Conditional 3). اسکنر محتوایی را «محافظت‌شده» می‌شمارد که ۸۸ حتماً اجرا
 * نمی‌کند؛ جست‌وجوی نام قابلیت در متن شرط کافی نیست، چون `@supports not (…)` درست برعکس است: ۸۸ درون آن را اجرا می‌کند.
 *
 *  - `applies`: ۸۸ محتوا را اجرا می‌کند؛  `skipped`: اجرا نمی‌کند؛
 *  - `invalid`: ۸۸ شرط را نمی‌شناسد (`<general-enclosed>`)، پس هم خودش و هم `not` آن اجرا نمی‌شود؛
 *  - `unsure`: داده کافی نیست؛ محافظت به شمار نمی‌آید.
 */
export type Supports = 'applies' | 'skipped' | 'invalid' | 'unsure'

export interface SupportsQueries {
  declaration(prop: string, value: string): boolean | null
  selector(selector: string): boolean | null
}

/** بخش‌های سطح بیرونی: گروه‌های پرانتزی، تابع‌ها و کلمه‌ها */
function tokens(text: string): string[] {
  const out: string[] = []
  let i = 0
  while (i < text.length) {
    if (/\s/u.test(text[i] ?? '')) {
      i++
      continue
    }
    const start = i
    while (i < text.length && !/[\s(]/u.test(text[i] ?? '')) i++
    if (text[i] === '(') {
      let depth = 0
      let quote = ''
      for (; i < text.length; i++) {
        const ch = text[i] ?? ''
        if (quote) {
          if (ch === '\\') i++
          else if (ch === quote) quote = ''
        } else if (ch === '"' || ch === "'") quote = ch
        else if (ch === '(') depth++
        else if (ch === ')' && --depth === 0) {
          i++
          break
        }
      }
    }
    out.push(text.slice(start, i))
  }
  return out
}

const of = (known: boolean | null): Supports => (known === null ? 'unsure' : known ? 'applies' : 'skipped')

function negate(v: Supports): Supports {
  return v === 'applies' ? 'skipped' : v === 'skipped' ? 'applies' : v
}

function all(vs: Supports[]): Supports {
  if (vs.includes('skipped')) return 'skipped'
  if (vs.includes('unsure')) return 'unsure'
  return vs.includes('invalid') ? 'invalid' : 'applies'
}

function any(vs: Supports[]): Supports {
  if (vs.includes('applies')) return 'applies'
  if (vs.includes('unsure')) return 'unsure'
  return vs.includes('invalid') ? 'invalid' : 'skipped'
}

function atom(token: string, q: SupportsQueries): Supports {
  const fn = /^([\w-]*)\(([\s\S]*)\)$/u.exec(token)
  if (!fn) return 'unsure'
  const [, name = '', body = ''] = fn
  if (name.toLowerCase() === 'selector') return of(q.selector(body.trim()))
  // font-tech()، font-format()، at-rule() و هر تابع دیگر پس از ۸۸ آمده‌اند
  if (name !== '') return 'invalid'
  const decl = /^\s*(-{0,2}[a-z][\w-]*)\s*:([\s\S]*)$/iu.exec(body)
  if (decl) return of(q.declaration((decl[1] ?? '').toLowerCase(), (decl[2] ?? '').trim()))
  return evaluateSupports(body, q)
}

export function evaluateSupports(condition: string, q: SupportsQueries): Supports {
  const parts = tokens(condition)
  if ((parts[0] ?? '').toLowerCase() === 'not' && parts.length === 2) return negate(atom(parts[1] ?? '', q))
  const operands = parts.filter((_, i) => i % 2 === 0).map((p) => atom(p, q))
  const operators = new Set(parts.filter((_, i) => i % 2 === 1).map((p) => p.toLowerCase()))
  if (parts.length % 2 === 0 || operators.size > 1) return 'unsure'
  if (operators.size === 0) return operands[0] ?? 'unsure'
  if (operators.has('and')) return all(operands)
  return operators.has('or') ? any(operands) : 'unsure'
}

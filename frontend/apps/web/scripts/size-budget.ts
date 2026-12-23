/**
 * بودجهٔ JS برنامهٔ مستأجر (۰۱ §۵-۲۳-۹) از روی خود خروجی build، برای `.size-limit.ts`.
 *
 * نام chunkها در پیکربندی نوشته نمی‌شود: chunk تنبل تازه از همان لحظه‌ای که ساخته می‌شود بودجه دارد.
 *  - ورودی: اسکریپت‌های `index.html` و مسیر اول، با همهٔ importهای ایستای آن‌ها (همه پیش از نخستین نمایش بار می‌شوند)؛
 *  - هر chunk دیگر: خودش با importهای ایستایش، جز آن‌چه ورودی پیش‌تر آورده است؛ پس خرد کردن یک مسیر به chunkهای
 *    مشترک، بودجه را دور نمی‌زند.
 *
 * گراف import از خود فایل‌ها خوانده می‌شود، نه از manifest: manifest مسیر فایل‌های منبع را در `dist/` منتشر می‌کرد.
 */
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
import { dirname, join, relative } from 'node:path'
import * as acorn from 'acorn'

export interface SizeCheck {
  name: string
  path: string[]
  gzip: true
  limit: string
}

export const ENTRY_LIMIT = '200 KB'
export const LAZY_LIMIT = '120 KB'
/** مسیر `/`؛ همیشه همراه ورودی بار می‌شود (`src/router`) */
export const FIRST_ROUTE = /^HomePage-/u

function jsFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name)
    return statSync(path).isDirectory() ? jsFiles(path) : /\.m?js$/u.test(name) ? [path] : []
  })
}

/** importهای ایستای یک فایل؛ `import()` پویا در آن نیست */
function staticImports(file: string): string[] {
  const ast = acorn.parse(readFileSync(file, 'utf8'), { ecmaVersion: 'latest', sourceType: 'module' })
  return ast.body.flatMap((s) => {
    if (s.type !== 'ImportDeclaration' && s.type !== 'ExportNamedDeclaration' && s.type !== 'ExportAllDeclaration')
      return []
    const from = s.source?.value
    return typeof from === 'string' ? [join(dirname(file), from)] : []
  })
}

/** یک فایل با همهٔ importهای ایستای مستقیم و غیرمستقیمش */
function closure(roots: readonly string[], graph: ReadonlyMap<string, readonly string[]>): Set<string> {
  const seen = new Set<string>()
  const queue = [...roots]
  for (let file = queue.pop(); file !== undefined; file = queue.pop()) {
    if (seen.has(file)) continue
    const next = graph.get(file)
    if (!next) throw new Error(`size budget: ${file} is imported but missing from the build output`)
    seen.add(file)
    queue.push(...next)
  }
  return seen
}

/** @param root ریشه‌ای که مسیرهای خروجی نسبت به آن است (پوشهٔ پیکربندی size-limit) */
export function webJsChecks(dist: string, root: string): SizeCheck[] {
  const index = join(dist, 'index.html')
  if (!existsSync(index)) throw new Error(`size budget: ${index} not found; run the build first`)
  const files = jsFiles(dist)
  const graph = new Map(files.map((f) => [f, staticImports(f)]))
  const scripts = [...readFileSync(index, 'utf8').matchAll(/<script[^>]*\bsrc="([^"]+)"/gu)].map((m) =>
    join(dist, m[1] ?? ''),
  )
  const base = (f: string) => relative(join(dist, 'assets'), f)
  const first = files.filter((f) => FIRST_ROUTE.test(base(f)))
  if (scripts.length === 0) throw new Error('size budget: index.html has no entry script')
  if (first.length !== 1) throw new Error(`size budget: expected one first-route chunk, found ${String(first.length)}`)

  const paths = (set: Iterable<string>) => [...set].map((f) => relative(root, f))
  const initial = closure([...scripts, ...first], graph)
  return [
    {
      name: `web: entry JS — framework, shell and first route, with static imports (gzip) ≤ ${ENTRY_LIMIT} (01 §5-23-9)`,
      path: paths(initial),
      gzip: true,
      limit: ENTRY_LIMIT,
    },
    ...files
      .filter((f) => !initial.has(f))
      .map((f): SizeCheck => {
        const own = [...closure([f], graph)].filter((x) => !initial.has(x))
        const extra = own.length > 1 ? ` + ${String(own.length - 1)} shared` : ''
        return {
          name: `web: lazy chunk ${base(f).replace(/-[\w-]{8}\.m?js$/u, '')}${extra} (gzip) ≤ ${LAZY_LIMIT}`,
          path: paths(own),
          gzip: true,
          limit: LAZY_LIMIT,
        }
      }),
  ]
}

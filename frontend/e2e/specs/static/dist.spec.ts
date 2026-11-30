import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'
import { expect, test } from '@playwright/test'

/**
 * خروجی build (بی مرورگر): هیچ نشانی بیرونی که بارگذاری شود (INV-ARCH-10؛ job `build-fe` در ۰۱ §۵-۱۶)، هیچ
 * اسکریپت درون‌خطی (CSP `script-src 'self'`) و هیچ CDN فونت. نشانی‌هایی که فقط متن‌اند (فضای نام XML، پیوند مستندات
 * خطای Vue، بنر مجوز Tailwind) با دلیل مجازند.
 */
const FRONTEND = resolve(import.meta.dirname, '../../..')
const DISTS = ['apps/web/dist', 'apps/pos/dist', 'apps/pos/dist-modern']
const ALLOWED_URLS: readonly { pattern: RegExp; reason: string }[] = [
  {
    pattern:
      /^http:\/\/www\.w3\.org\/(?:2000\/svg|1999\/xlink|1998\/Math\/MathML|XML\/1998\/namespace|2000\/xmlns\/)$/u,
    reason: 'XML namespace URI (never fetched)',
  },
  {
    pattern: /^https:\/\/vuejs\.org\/error-reference\/(?:#runtime-\$\{\w+\})?$/u,
    reason: 'Vue production error message text (never fetched)',
  },
  {
    pattern: /^https:\/\/github\.com\/zloirock\/core-js(?:\/blob\/v[\d.]+\/LICENSE)?$/u,
    reason: 'core-js version metadata string in the polyfill chunk (never fetched)',
  },
  { pattern: /^https:\/\/tailwindcss\.com$/u, reason: 'Tailwind license banner comment' },
]

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n)
    return statSync(p).isDirectory() ? walk(p) : [p]
  })
}

for (const dist of DISTS) {
  test(`${dist}: no external URLs, no inline scripts`, () => {
    const files = walk(resolve(FRONTEND, dist)).filter((f) => /\.(?:html|js|css|svg|json|webmanifest)$/u.test(f))
    expect(files.length).toBeGreaterThan(2)
    const external: string[] = []
    for (const file of files) {
      const text = readFileSync(file, 'utf8')
      for (const m of text.matchAll(/https?:\/\/[^\s"'`)<>\\]+/gu)) {
        const url = m[0].replace(/[.,;]+$/u, '')
        if (!ALLOWED_URLS.some((a) => a.pattern.test(url))) external.push(`${relative(FRONTEND, file)}: ${url}`)
      }
      if (file.endsWith('.html')) {
        const inline = [...text.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/gu)].filter(
          (s) => (s[1] ?? '').trim() !== '',
        )
        expect(inline, `${file} inline scripts`).toEqual([])
        expect(text).toContain('http-equiv="Content-Security-Policy"')
        // دو وزن فونت preload می‌شوند (۰۱ §۵-۲۳-۹)
        expect(text.match(/<link rel="preload" as="font" type="font\/woff2"/gu)).toHaveLength(2)
      }
    }
    expect(external).toEqual([])
  })
}

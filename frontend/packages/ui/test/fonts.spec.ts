import { createHash } from 'node:crypto'
import { readFileSync, readdirSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

/**
 * فونت خودمیزبان (۰۱ §۵-۲۳-۴ و §۵-۲۳-۹؛ R-09): زیرمجموعه‌های commitشده دقیقاً همان‌اند که manifest می‌گوید، منبع
 * همان بستهٔ npm پین‌شده است، ۴ وزن 400، 500، 700 و 800، و کل ≤ ۱۶۰ KB. بازسازی بایت‌به‌بایت و tnum را
 * `pnpm --filter @hk/ui fonts:verify` (fontTools و HarfBuzz) می‌سنجد.
 */
const UI = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const FONTS = resolve(UI, 'src/fonts')
const sha256 = (path: string) => createHash('sha256').update(readFileSync(path)).digest('hex')

interface FontManifest {
  package: string
  totalBytes: number
  files: { weight: number; file: string; source: string; sourceSha256: string; sha256: string; bytes: number }[]
}
const manifest = JSON.parse(readFileSync(resolve(FONTS, 'fonts.lock.json'), 'utf8')) as FontManifest

describe('Vazirmatn subsets', () => {
  it('ships exactly four weights from the pinned npm package', () => {
    expect(manifest.package).toBe('vazirmatn@33.0.3')
    expect(manifest.files.map((f) => f.weight)).toEqual([400, 500, 700, 800])
    expect(
      readdirSync(FONTS)
        .filter((f) => f.endsWith('.woff2'))
        .sort(),
    ).toEqual(manifest.files.map((f) => f.file).sort())
  })
  it.each(manifest.files)('$file matches its manifest hash and size', (f) => {
    const path = resolve(FONTS, f.file)
    expect(sha256(path)).toBe(f.sha256)
    expect(readFileSync(path).byteLength).toBe(f.bytes)
  })
  it.each(manifest.files)('source of $file is the pinned upstream file', (f) => {
    expect(sha256(resolve(UI, 'node_modules', f.source))).toBe(f.sourceSha256)
  })
  it('stays within the 160 KB font budget (§5-23-9)', () => {
    const total = manifest.files.reduce((s, f) => s + f.bytes, 0)
    expect(total).toBe(manifest.totalBytes)
    expect(total).toBeLessThanOrEqual(160 * 1024)
  })
  it('fonts.css declares each weight once, self-hosted, with font-display swap', () => {
    const css = readFileSync(resolve(UI, 'src/styles/fonts.css'), 'utf8')
    for (const f of manifest.files) {
      expect(css).toContain(`url('../fonts/${f.file}')`)
      expect(css).toContain(`font-weight: ${String(f.weight)};`)
    }
    expect(css.match(/@font-face/gu)).toHaveLength(4)
    expect(css.match(/font-display: swap/gu)).toHaveLength(4)
    expect(css).not.toMatch(/url\(['"]?(https?:)?\/\//u)
  })
})

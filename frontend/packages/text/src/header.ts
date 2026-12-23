/**
 * نرمال‌سازی سرستون فایل ورودی مهاجرت — هم‌ارز `migration.norm_header` (60_migration.sql) و
 * `hesabketab.migration.domain.headers.norm_header`. بردارها: docs/design/sql/tests/mig_header_norm_v1.json.
 */

const LETTERS_FROM = Array.from('\u{064A}\u{0649}\u{0626}\u{0643}\u{0629}\u{06C0}\u{0623}\u{0625}\u{0622}\u{0624}')
const LETTERS_TO = Array.from('\u{06CC}\u{06CC}\u{06CC}\u{06A9}\u{0647}\u{0647}\u{0627}\u{0627}\u{0627}\u{0648}')
const LETTER_MAP = new Map(LETTERS_FROM.map((ch, i) => [ch, LETTERS_TO[i] ?? '']))

export function normHeader(input: string | null | undefined): string {
  let s = ''
  for (const ch of (input ?? '').normalize('NFKC')) {
    const letter = LETTER_MAP.get(ch) ?? ch
    const cp = letter.codePointAt(0) ?? 0
    if (cp >= 0x06f0 && cp <= 0x06f9) s += String(cp - 0x06f0)
    else if (cp >= 0x0660 && cp <= 0x0669) s += String(cp - 0x0660)
    else s += letter
  }
  s = s.replace(/[\u{064B}-\u{0670}\u{065F}\u{0640}]/gu, '')
  s = s.replaceAll('\u{200C}', ' ').replaceAll('\u{200F}', '').replaceAll('\u{200E}', '')
  s = s.replace(/[()[\]{}:/\\\-_.\u{060C},*#]+/gu, ' ')
  // `\s` در PostgreSQL با LC_CTYPE 'C.UTF-8' (دستور R-DB) = iswspace در glibc: بی U+0085، U+00A0، U+2007، U+202F و U+FEFF
  s = s.replace(/[ \t\n\v\f\r\u{1680}\u{2000}-\u{2006}\u{2008}-\u{200A}\u{2028}\u{2029}\u{205F}\u{3000}]+/gu, ' ')
  // حذف نویسهٔ پنهان میان حرف و نشانه ترکیب تازه می‌سازد؛ بی NFC پایانی خروجی خودتوان نیست
  return lowerSimple(s.replace(/^ +| +$/gu, '')).normalize('NFC')
}

/**
 * `lower()` در PostgreSQL (towlower نویسه‌به‌نویسه): نگاشت سادهٔ یونیکد، نه نگاشت کامل JS
 * (مثلاً «İ» → «i» نه «i̇»، و سیگمای پایانی بدون بافت).
 */
function lowerSimple(s: string): string {
  let out = ''
  for (const ch of s) {
    const lower = ch.toLowerCase()
    out += Array.from(lower).length === 1 ? lower : (Array.from(lower)[0] ?? ch)
  }
  return out
}

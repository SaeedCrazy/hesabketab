/**
 * نرمال‌سازی متن فارسی «fa-norm-v1» — هم‌ارز بایت‌به‌بایت توابع SQL
 * `core.fa_normalize_text`، `core.fa_normalize_ident` و `core.fa_search_key` (docs/design/sql/10_core.sql)
 * و همتای پایتونی `hesabketab.kernel.text`. بردارهای مشترک: testdata/text/fa_norm_v1.json.
 * از نخستین انتشار هر تغییر رفتاری = نسخهٔ تازه (fa-norm-v2) در هر سه زبان، نه ویرایش این نسخه.
 *
 * پس از هر نگاشت، NFC دوباره اجرا می‌شود تا خروجی خودتوان بماند (INV-TXT-02): حذف کشیده یا ZWNJ دو اعراب را
 * کنار هم می‌آورد و کوچک شدن حرف لاتین ترکیب تازه می‌سازد.
 */

export const NORMALIZER_VERSION = 'fa-norm-v1'

/** نگاشت نویسه‌به‌نویسهٔ `normalize(translate(…), NFC)` در PostgreSQL: مقصد خالی یعنی حذف */
function translator(from: string, to: string): (s: string) => string {
  const src = Array.from(from)
  const dst = Array.from(to)
  const map = new Map<string, string>()
  src.forEach((ch, i) => {
    if (!map.has(ch)) map.set(ch, dst[i] ?? '')
  })
  return (s) => {
    let out = ''
    for (const ch of s) out += map.get(ch) ?? ch
    return out.normalize('NFC')
  }
}

/** `btrim(s, chars)` در PostgreSQL */
function btrim(s: string, chars: string): string {
  const set = new Set(Array.from(chars))
  const cps = Array.from(s)
  let start = 0
  let end = cps.length
  while (start < end && set.has(cps[start] ?? '')) start++
  while (end > start && set.has(cps[end - 1] ?? '')) end--
  return cps.slice(start, end).join('')
}

const SPACES_19 = ' '.repeat(19)
const TEXT_TRANSLATE = translator(
  // ي ى ك ہ، ارقام عربی، فاصله‌های گوناگون، شکست خط، و (بی مقصد = حذف) کشیده، کنترل جهت، ZWSP، BOM، SHY
  '\u{064A}\u{0649}\u{0643}\u{06C1}' +
    '\u{0660}\u{0661}\u{0662}\u{0663}\u{0664}\u{0665}\u{0666}\u{0667}\u{0668}\u{0669}' +
    '\u0009\u000B\u000C\u{00A0}\u{1680}\u{2000}\u{2001}\u{2002}\u{2003}\u{2004}\u{2005}\u{2006}\u{2007}\u{2008}\u{2009}\u{200A}\u{202F}\u{205F}\u{3000}' +
    '\u000D\u0085\u{2028}\u{2029}' +
    '\u{0640}\u{061C}\u{200B}\u{200E}\u{200F}\u{202A}\u{202B}\u{202C}\u{202D}\u{202E}\u{2066}\u{2067}\u{2068}\u{2069}\u{FEFF}\u{00AD}',
  '\u{06CC}\u{06CC}\u{06A9}\u{0647}' +
    '\u{06F0}\u{06F1}\u{06F2}\u{06F3}\u{06F4}\u{06F5}\u{06F6}\u{06F7}\u{06F8}\u{06F9}' +
    SPACES_19 +
    '\n\n\n\n',
)

const IDENT_TRANSLATE = translator(
  '\u{06F0}\u{06F1}\u{06F2}\u{06F3}\u{06F4}\u{06F5}\u{06F6}\u{06F7}\u{06F8}\u{06F9}\n\u{200C}',
  '0123456789 ',
)

const SEARCH_TRANSLATE = translator(
  '\u{0622}\u{0623}\u{0625}\u{0671}\u{0624}\u{0626}\u{06C0}\u{0629}ABCDEFGHIJKLMNOPQRSTUVWXYZ' +
    '\u{064B}\u{064C}\u{064D}\u{064E}\u{064F}\u{0650}\u{0651}\u{0652}\u{0653}\u{0654}\u{0655}\u{0656}\u{0657}\u{0658}\u{0659}\u{065A}\u{065B}\u{065C}\u{065D}\u{065E}\u{065F}\u{0670}' +
    '\u{06D6}\u{06D7}\u{06D8}\u{06D9}\u{06DA}\u{06DB}\u{06DC}\u{06DF}\u{06E0}\u{06E1}\u{06E2}\u{06E3}\u{06E4}\u{06E5}\u{06E6}\u{06E7}\u{06E8}\u{06EA}\u{06EB}\u{06EC}\u{06ED}',
  '\u{0627}\u{0627}\u{0627}\u{0627}\u{0648}\u{06CC}\u{0647}\u{0647}abcdefghijklmnopqrstuvwxyz',
)

/** متن آزاد (نام، شرح): NFKC، یکسان‌سازی حروف و ارقام عربی، حذف کشیده و کنترل جهت، ZWNJ حفظ */
export function normalizeFaText(input: string): string {
  let s = TEXT_TRANSLATE(input.normalize('NFKC').replaceAll('\r\n', '\n'))
  s = s.replace(/\u{200C}{2,}/gu, '\u{200C}')
  s = s.replace(/\u{200C}*([ \n])\u{200C}*/gu, '$1')
  s = s.replace(/ {2,}/gu, ' ')
  s = s.replace(/ ?\n ?/gu, '\n')
  s = s.replace(/\n{3,}/gu, '\n\n')
  return btrim(s, ' \n\u{200C}')
}

/** شناسه (کد، شماره، کد ملی، بارکد): متن نرمال + ارقام ASCII، بی ZWNJ و بی خط جدید */
export function normalizeFaIdent(input: string): string {
  return btrim(IDENT_TRANSLATE(normalizeFaText(input)).replace(/ {2,}/gu, ' '), ' ')
}

/** کلید جست‌وجو: شناسهٔ نرمال + حذف اعراب + یکسان‌سازی الف و همزه و ة + حروف کوچک ASCII */
export function faSearchKey(input: string): string {
  return btrim(SEARCH_TRANSLATE(normalizeFaIdent(input)).replace(/ {2,}/gu, ' '), ' ')
}

export type NormalizeMode = 'text' | 'ident' | 'search'

/** `normalizeFa(s, mode)` (۰۱ §۵-۲۳-۲) */
export function normalizeFa(input: string, mode: NormalizeMode = 'text'): string {
  switch (mode) {
    case 'text':
      return normalizeFaText(input)
    case 'ident':
      return normalizeFaIdent(input)
    case 'search':
      return faSearchKey(input)
  }
}

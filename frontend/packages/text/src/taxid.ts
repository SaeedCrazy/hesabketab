/**
 * شمارهٔ منحصربه‌فرد مالیاتی (taxid) سامانهٔ مؤدیان — RC_DCPS.SN V1.3.
 * هم‌ارز `tax.taxid_build` / `tax.taxid_valid` (50_compliance.sql) و `migration.taxid_is_valid` (60_migration.sql).
 * رقم کنترل با جدول جایگشت **رسمی** SDK (سطرهای ۴ و ۷ با جدول درسی Verhoeff فرق دارند).
 * بردارها: docs/design/sql/tests/moadian_taxid_vectors_v1.json و mig_taxid_v1.json.
 */

const D: readonly (readonly number[])[] = [
  [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
  [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
  [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
  [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
  [4, 0, 1, 2, 3, 9, 5, 6, 7, 8],
  [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
  [6, 5, 9, 8, 7, 1, 0, 4, 3, 2],
  [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
  [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
  [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
/** جدول p مطابق ir.gov.tax.tpis.sdk.utils.VerhoeffAlgorithm (نه جدول استاندارد) */
const P: readonly (readonly number[])[] = [
  [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
  [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
  [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
  [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
  [9, 4, 5, 3, 1, 2, 6, 8, 7, 0],
  [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
  [2, 7, 9, 3, 8, 0, 6, 4, 1, 5],
  [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
const INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9] as const

const MAX_DAY = 0xfffff
const MAX_SERIAL = 0xffffffffffn

export function verhoeffCheckDigit(digits: string): number | null {
  if (!/^[0-9]+$/u.test(digits)) return null
  let c = 0
  const n = digits.length
  for (let i = 0; i < n; i++) {
    const d = digits.charCodeAt(n - 1 - i) - 48
    c = D[c]?.[P[(i + 1) % 8]?.[d] ?? 0] ?? 0
  }
  return INV[c] ?? 0
}

/** `str.zfill` پایتون: فقط کوتاه‌تر را صفر جلو می‌گیرد و هرگز نمی‌بُرد */
const zfill = (s: string, width: number) => (s.length < width ? s.padStart(width, '0') : s)

/** رشتهٔ ورودی Verhoeff: حرف حافظه ← کد ASCII، رقم بی‌تغییر؛ + zfill(روز، ۶) + zfill(سریال، ۱۲) */
export function taxidControlString(memory: string, day: number, serial: bigint): string {
  let mem = ''
  for (const ch of memory.toUpperCase()) mem += /[0-9]/u.test(ch) ? ch : String(ch.codePointAt(0))
  return mem + zfill(String(day), 6) + zfill(serial.toString(), 12)
}

/** ساخت taxid ۲۲ نویسه‌ای؛ بیرون از بازهٔ قالب ⇒ null (هرگز بریده نمی‌شود) */
export function buildTaxid(memory: string, day: number, serial: bigint): string | null {
  if (Array.from(memory).length !== 6 || !Number.isInteger(day) || day < 0 || day > MAX_DAY) return null
  if (serial < 0n || serial > MAX_SERIAL) return null
  const check = verhoeffCheckDigit(taxidControlString(memory, day, serial))
  if (check === null) return null
  return (
    memory.toUpperCase() +
    day.toString(16).toUpperCase().padStart(5, '0') +
    serial.toString(16).toUpperCase().padStart(10, '0') +
    String(check)
  )
}

/** اعتبارسنج سخت‌گیر (فقط شکل متعارف با حروف بزرگ) */
export function isValidTaxid(p: string): boolean {
  if (!/^[0-9A-Z]{6}[0-9A-F]{5}[0-9A-F]{10}[0-9]$/u.test(p)) return false
  const day = Number.parseInt(p.slice(6, 11), 16)
  const serial = BigInt(`0x${p.slice(11, 21)}`)
  return buildTaxid(p.slice(0, 6), day, serial) === p
}

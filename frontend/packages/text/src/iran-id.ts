/**
 * اعتبارسنج‌های شناسهٔ ایرانی — هم‌ارز `ref.is_valid_*` (docs/design/sql/25_masterdata.sql) و
 * `hesabketab.kernel.validators.iran`. ورودی از پیش نرمال است (ارقام ASCII، بی فاصله)؛ برای ورودی کاربر
 * اول `normalizeFaIdent` را صدا بزنید. بردارهای مشترک: docs/design/sql/tests/iran_id_vectors_v1.json.
 */

const ALL_SAME = /^(.)\1*$/u

const digitAt = (s: string, i: number): number => s.charCodeAt(i) - 48

/** کد ملی ۱۰ رقمی با رقم کنترل مبنای ۱۱ */
export function isValidNationalCode(p: string): boolean {
  if (!/^[0-9]{10}$/u.test(p) || ALL_SAME.test(p)) return false
  let sum = 0
  for (let i = 0; i < 9; i++) sum += digitAt(p, i) * (10 - i)
  const r = sum % 11
  return digitAt(p, 9) === (r < 2 ? r : 11 - r)
}

const LEGAL_WEIGHTS = [29, 27, 23, 19, 17] as const

/** شناسهٔ ملی شخص حقوقی ۱۱ رقمی */
export function isValidLegalNationalId(p: string): boolean {
  if (!/^[0-9]{11}$/u.test(p) || p.slice(3, 9) === '000000') return false
  const tenth = digitAt(p, 9)
  let sum = 0
  for (let i = 0; i < 10; i++) sum += (digitAt(p, i) + tenth + 2) * (LEGAL_WEIGHTS[i % 5] ?? 0)
  const r = sum % 11
  return digitAt(p, 10) === (r === 10 ? 0 : r)
}

/** کد اقتصادی: ۱۱ یا ۱۴ رقم (قالب ۱۲ رقمی قدیم رد می‌شود) */
export function isValidEconomicCode(p: string): boolean {
  return /^(?:[0-9]{11}|[0-9]{14})$/u.test(p)
}

/** کد پستی ۱۰ رقمی */
export function isValidPostalCode(p: string): boolean {
  return /^[0-9]{10}$/u.test(p)
}

/** شبا (IBAN ایران): IR + ۲۴ رقم، mod 97 = 1 */
export function isValidSheba(p: string): boolean {
  if (!/^IR[0-9]{24}$/u.test(p)) return false
  const rearranged = `${p.slice(4)}1827${p.slice(2, 4)}`
  let rem = 0
  for (let i = 0; i < rearranged.length; i++) rem = (rem * 10 + digitAt(rearranged, i)) % 97
  return rem === 1
}

/** شمارهٔ کارت ۱۶ رقمی (Luhn؛ همهٔ رقم‌های یکسان رد) */
export function isValidCardNumber(p: string): boolean {
  if (!/^[0-9]{16}$/u.test(p) || ALL_SAME.test(p)) return false
  let sum = 0
  for (let i = 0; i < 16; i++) {
    const v = digitAt(p, i) * (i % 2 === 0 ? 2 : 1)
    sum += v > 9 ? v - 9 : v
  }
  return sum % 10 === 0
}

/** رقم کنترل GTIN برای بدنهٔ ۷، ۱۱، ۱۲ یا ۱۳ رقمی؛ بدنهٔ نامعتبر ⇒ null */
export function gtinCheckDigit(body: string): number | null {
  if (!/^(?:[0-9]{7}|[0-9]{11,13})$/u.test(body)) return null
  let sum = 0
  for (let j = 0; j < body.length; j++) sum += digitAt(body, body.length - 1 - j) * (j % 2 === 0 ? 3 : 1)
  return (10 - (sum % 10)) % 10
}

/** GTIN-8، UPC-A (۱۲)، EAN-13 و GTIN-14 */
export function isValidGtin(p: string): boolean {
  if (!/^(?:[0-9]{8}|[0-9]{12,14})$/u.test(p)) return false
  return gtinCheckDigit(p.slice(0, -1)) === digitAt(p, p.length - 1)
}

export type IranIdKind =
  | 'national_code'
  | 'legal_national_id'
  | 'economic_code'
  | 'postal_code'
  | 'sheba'
  | 'card_number'
  | 'gtin'

export const IRAN_ID_VALIDATORS: Readonly<Record<IranIdKind, (p: string) => boolean>> = {
  national_code: isValidNationalCode,
  legal_national_id: isValidLegalNationalId,
  economic_code: isValidEconomicCode,
  postal_code: isValidPostalCode,
  sheba: isValidSheba,
  card_number: isValidCardNumber,
  gtin: isValidGtin,
}

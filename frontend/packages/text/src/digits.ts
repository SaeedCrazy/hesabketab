/** ارقام فارسی (U+06F0..U+06F9) */
export const PERSIAN_DIGITS = '۰۱۲۳۴۵۶۷۸۹'
/** ارقام عربی-هندی (U+0660..U+0669) */
export const ARABIC_INDIC_DIGITS = '٠١٢٣٤٥٦٧٨٩'

export type DigitStyle = 'fa' | 'latin'

/** هر سه نوع رقم (فارسی، عربی، لاتین) را به ASCII برمی‌گرداند؛ بقیهٔ متن دست نمی‌خورد */
export function toLatinDigits(s: string): string {
  return s.replace(/[۰-۹٠-٩]/gu, (d) => {
    const cp = d.codePointAt(0) ?? 0
    return String(cp >= 0x06f0 ? cp - 0x06f0 : cp - 0x0660)
  })
}

/** ارقام ASCII و عربی را به ارقام فارسی برمی‌گرداند (برای نمایش) */
export function toPersianDigits(s: string): string {
  return toLatinDigits(s).replace(/[0-9]/gu, (d) => PERSIAN_DIGITS.charAt(Number(d)))
}

/** نمایش رقم‌ها با سبک خواسته‌شده */
export function withDigits(s: string, style: DigitStyle): string {
  return style === 'fa' ? toPersianDigits(s) : toLatinDigits(s)
}

/** فقط رقم (هر سه نوع)، دست‌کم یکی */
export function isAllDigits(s: string): boolean {
  return /^[0-9۰-۹٠-٩]+$/u.test(s)
}

/**
 * کلاینت نوع‌دار API حساب‌کتاب. کد خطاها از کاتالوگ backend تولید می‌شود (`hk codegen errors`)؛ متن فارسی و انگلیسی آن‌ها
 * در `@hk/i18n` با کلید `errors.<code>.title` و `errors.<code>.detail` است.
 */
import { ERROR_CODES, type ErrorCode } from './generated/error-codes.ts'

export { ERROR_CODES, type ErrorCode }

/** آیا سرور کدی فرستاده که این نسخهٔ کلاینت می‌شناسد؟ کد ناشناخته خطا نیست: سرور ممکن است تازه‌تر باشد. */
export function isErrorCode(value: string): value is ErrorCode {
  return Object.hasOwn(ERROR_CODES, value)
}

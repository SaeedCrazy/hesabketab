/**
 * کلاینت نوع‌دار API حساب‌کتاب (۰۱ §۵-۲۲-۴). کد خطا، نگاشت عملیات و نوع‌ها با `hk codegen all` از backend تولید می‌شوند؛ متن
 * فارسی و انگلیسی خطا در `@hk/i18n` با کلید `errors.<code>.title` و `errors.<code>.detail` است.
 */
export type { Amount, IsoDate, IsoDateTime, Qty, Rate, Uuid } from './brands.ts'
export { createHkClient, type HkClientInfo, type HkClientOptions, type OperationPolicy } from './client.ts'
export { ERROR_CODES, type ErrorCode } from './generated/error-codes.ts'
export { OPERATIONS, type OperationId } from './generated/operations.ts'
export type { components, operations, paths } from './generated/schema.d.ts'
export { HkProblem, isErrorCode, type ProblemItem } from './problem.ts'
export type { HkFetch, RetryPolicy } from './retry.ts'
export { uuid7 } from './uuid.ts'

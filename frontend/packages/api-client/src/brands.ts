/**
 * نوع‌های برنددار پاسخ‌های API. شکل `Amount` و `IsoDate` همان نوع‌های `@hk/money` و `@hk/jalali` است، پس مقدار API مستقیم به
 * آن بسته‌ها داده می‌شود (test/schema.spec.ts برابری را می‌سنجد).
 */
type Brand<Name extends string> = string & { readonly __brand: Name }

/** مبلغ دهدهی؛ همیشه رشته، هرگز `number` (INV-API-06). */
export type Amount = Brand<'Amount'>
export type Qty = Brand<'Qty'>
export type Rate = Brand<'Rate'>
/** تاریخ میلادی `YYYY-MM-DD`؛ نمایش شمسی کار `@hk/jalali` است. */
export type IsoDate = Brand<'IsoDate'>
export type IsoDateTime = Brand<'IsoDateTime'>
export type Uuid = Brand<'Uuid'>

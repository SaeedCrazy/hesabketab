import type { components } from '@hk/api-client'

export type Definition = components['schemas']['SettingDefinitionOut']
export type Setting = components['schemas']['SettingOut']
export type SettingLevel = components['schemas']['SettingLevel']

export interface Place {
  readonly level: SettingLevel
  readonly company_id?: Setting['stored'][number]['company_id']
  readonly branch_id?: Setting['stored'][number]['branch_id']
}

export interface BusinessHours {
  start: string
  end: string
  /** روزهای تعطیل با شمارهٔ ISO: دوشنبه ۱ تا یکشنبه ۷ */
  weekend: number[]
}

/** روی وب همیشه تقویم شمسی دیده می‌شود، پس این تنظیم در این صفحه کاری نمی‌کند و نشان داده نمی‌شود. */
const HIDDEN = new Set(['core.calendar_display'])

/**
 * واحد نمایش مبلغ را همهٔ صفحه‌ها از `/meta/client-config` می‌گیرند و آن پاسخ شرکت را نمی‌شناسد. تا وقتی چنین است مقداری که برای یک
 * شرکت ذخیره می‌شد هیچ‌جا دیده نمی‌شد؛ پس فقط در سطح کسب‌وکار عرضه می‌شود.
 */
const WHOLE_BUSINESS = new Set(['core.amount_display_unit'])

export function shownHere({ key, module, is_deprecated, allowed_levels }: Definition, level: SettingLevel): boolean {
  return (
    module === 'core' &&
    !is_deprecated &&
    !HIDDEN.has(key) &&
    !(level !== 'tenant' && WHOLE_BUSINESS.has(key)) &&
    allowed_levels.includes(level)
  )
}

interface Unit {
  readonly name: 'mb' | 'byte' | 'day' | 'hour' | 'minute' | 'second' | 'percent' | 'none'
  readonly factor: number
}
const NONE: Unit = { name: 'none', factor: 1 }
const UNITS: Readonly<Record<string, readonly Unit[]>> = {
  'core.attachment.max_size_bytes': [
    { name: 'mb', factor: 1024 * 1024 },
    { name: 'byte', factor: 1 },
  ],
  'core.idempotency.retention_s': [
    { name: 'day', factor: 86_400 },
    { name: 'second', factor: 1 },
  ],
  'core.security.session_absolute_s': [
    { name: 'hour', factor: 3600 },
    { name: 'minute', factor: 60 },
    { name: 'second', factor: 1 },
  ],
  'core.security.session_idle_s': [
    { name: 'minute', factor: 60 },
    { name: 'second', factor: 1 },
  ],
  'core.security.support_grant_max_h': [{ name: 'hour', factor: 1 }],
  'core.notification.sms_credit_warn_percent': [{ name: 'percent', factor: 1 }],
}

/** بزرگ‌ترین واحدی که مقدار در آن عدد درست است: ۱۸۰۰ ثانیه «۳۰ دقیقه» دیده می‌شود. */
export function unitOf(key: string, value: number): Unit {
  return (UNITS[key] ?? []).find(({ factor }) => value % factor === 0) ?? NONE
}

export function isBusinessHours(value: unknown): value is BusinessHours {
  return typeof value === 'object' && value !== null && 'start' in value && 'end' in value && 'weekend' in value
}

export function storedAt(setting: Setting, place: Place): Setting['stored'][number] | undefined {
  return setting.stored.find(
    (row) =>
      row.level === place.level &&
      row.company_id === (place.company_id ?? null) &&
      row.branch_id === (place.branch_id ?? null),
  )
}

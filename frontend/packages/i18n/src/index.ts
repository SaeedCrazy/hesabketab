/**
 * راه‌اندازی vue-i18n برای حساب‌کتاب (D-30، ۰۱ §۵-۲۳-۶): fa پیش‌فرض و RTL؛ en برای توسعه و آینده و تنبل بارگذاری
 * می‌شود. کلیدها به شکل `<module>.<screen>.<element>` و پیام‌ها ICU هستند؛ lint متن خام و کلید ناموجود در fa را رد می‌کند.
 * هر ماژول فایل خودش `locales/<lang>/<module>.json` را دارد؛ `hk codegen i18n` آن‌ها را به هم می‌پیوندد. متن خطاها
 * (`errors.<code>.title|detail`) از کاتالوگ backend تولید می‌شود.
 */
import { createI18n, useI18n, type I18n } from 'vue-i18n'
import fa from './generated/fa.ts'

export type MessageSchema = typeof fa
export type HkLocale = 'fa' | 'en'
export type Direction = 'rtl' | 'ltr'

export const DEFAULT_LOCALE: HkLocale = 'fa'
export const SUPPORTED_LOCALES: readonly HkLocale[] = ['fa', 'en']

export type HkI18n = I18n<
  { fa: MessageSchema; en: MessageSchema },
  Record<string, never>,
  Record<string, never>,
  HkLocale,
  false
>

export function directionOf(locale: HkLocale): Direction {
  return locale === 'fa' ? 'rtl' : 'ltr'
}

/** `<html lang dir>` از locale فعال (۰۱ §۵-۲۳-۶) */
export function applyDocumentLocale(locale: HkLocale, doc: Document = document): void {
  doc.documentElement.lang = locale
  doc.documentElement.dir = directionOf(locale)
}

export interface HkI18nOptions {
  locale?: HkLocale
  /** در توسعه هشدار کلید ناموجود؛ در تولید خاموش */
  warnMissing?: boolean
}

export function createHkI18n(options: HkI18nOptions = {}): HkI18n {
  const warn = options.warnMissing ?? false
  return createI18n<[MessageSchema], HkLocale, false>({
    legacy: false,
    locale: options.locale ?? DEFAULT_LOCALE,
    fallbackLocale: DEFAULT_LOCALE,
    messages: { fa } as { fa: MessageSchema; en: MessageSchema },
    missingWarn: warn,
    fallbackWarn: warn,
  }) as unknown as HkI18n
}

/** بارگذاری تنبل پیام‌های locale و اعمال آن بر سند */
export async function setLocale(i18n: HkI18n, locale: HkLocale, doc: Document = document): Promise<void> {
  if (locale === 'en' && !i18n.global.availableLocales.includes('en')) {
    const en = (await import('./generated/en.ts')).default
    i18n.global.setLocaleMessage('en', en)
  }
  i18n.global.locale.value = locale
  applyDocumentLocale(locale, doc)
}

/** useI18n نوع‌دار روی طرح پیام‌های fa */
export function useHkI18n() {
  return useI18n<{ message: MessageSchema }, HkLocale>()
}

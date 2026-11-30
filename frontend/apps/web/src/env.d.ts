/// <reference types="vite/client" />
import 'vue-router'

declare module 'vue-router' {
  interface RouteMeta {
    /** کلید i18n عنوان صفحه */
    titleKey?: string
    /** صفحهٔ بدون ورود (ورود و ۴۰۴) */
    public?: boolean
    /** چیدمان: shell (پیش‌فرض) یا blank */
    layout?: 'shell' | 'blank'
    /** جای صفحه در منو؛ منو از همین meta ساخته می‌شود (۰۱ §۵-۲۳-۳) */
    nav?: { section: 'daily' | 'accounting'; labelKey: string; order: number }
    /** مجوز لازم (فاز ۱: `can(permission)`) */
    permission?: string
  }
}

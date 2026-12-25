/// <reference types="vite/client" />
import type { Component } from 'vue'
import 'vue-router'

declare global {
  /** نسخهٔ برنامه از package.json (`X-HK-Client`) */
  const __HK_VERSION__: string
}

export type NavSection = 'daily' | 'accounting' | 'settings'

declare module 'vue-router' {
  interface RouteMeta {
    /** کلید i18n عنوان صفحه */
    titleKey?: string
    /**
     * چه کسی صفحه را می‌بیند: `guest` فقط کسی که وارد نشده، `anyone` همه، `signed-in` هر نشستی حتی نیمه‌کاره. نبود آن یعنی عضو با
     * نشست کامل.
     */
    audience?: 'guest' | 'anyone' | 'signed-in'
    /** چیدمان: shell (پیش‌فرض) یا blank */
    layout?: 'shell' | 'blank'
    /** جای صفحه در منو؛ منو از همین meta ساخته می‌شود (۰۱ §۵-۲۳-۳) */
    nav?: { section: NavSection; labelKey: string; order: number; icon: Component }
    /** مجوز لازم؛ نبود آن در کاربر صفحهٔ «دسترسی ندارید» می‌دهد */
    permission?: string
    /** صفحه به شرکت جاری بسته است و با عوض شدن شرکت از نو ساخته می‌شود */
    company?: boolean
  }
}

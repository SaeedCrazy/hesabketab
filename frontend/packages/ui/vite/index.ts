/**
 * یکپارچگی Vite بستهٔ UI که هر دو برنامه به کار می‌برند:
 * - preload دو وزن فونت (۴۰۰ و ۷۰۰؛ ۰۱ §۵-۲۳-۹)،
 * - برچسب CSP فقط در build (سیاست ۰۱ §۵-۲۳-۴). سرآیند واقعی را Caddy می‌فرستد؛ این برچسب همان سیاست را روی
 *   خروجی ایستا در E2E می‌سنجد. `frame-ancestors` در meta مجاز نیست و فقط در سرآیند است،
 * - پرچم‌های زمان build برای Vue و vue-i18n (حذف API قدیمی و devtools از bundle).
 */
import type { HtmlTagDescriptor, Plugin } from 'vite'

export const VUE_DEFINES = {
  __VUE_I18N_FULL_INSTALL__: 'false',
  __VUE_I18N_LEGACY_API__: 'false',
  __INTLIFY_PROD_DEVTOOLS__: 'false',
  __VUE_OPTIONS_API__: 'true',
  __VUE_PROD_DEVTOOLS__: 'false',
  __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: 'false',
} as const

export const CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self' data: blob:",
  "font-src 'self'",
  "connect-src 'self'",
  "worker-src 'self'",
  "base-uri 'none'",
  "form-action 'self'",
].join('; ')

const PRELOAD_WEIGHTS = /Vazirmatn-(?:Regular|Bold)\.subset-[\w-]+\.woff2$/u

export function hkHtml(): Plugin {
  let base = '/'
  return {
    name: 'hk:html',
    apply: 'build',
    enforce: 'post',
    configResolved(config) {
      base = config.base
    },
    transformIndexHtml: {
      order: 'post',
      handler(_html, ctx) {
        const fonts = Object.keys(ctx.bundle ?? {})
          .filter((f) => PRELOAD_WEIGHTS.test(f))
          .sort()
        const tags: HtmlTagDescriptor[] = [
          { tag: 'meta', attrs: { 'http-equiv': 'Content-Security-Policy', content: CSP }, injectTo: 'head-prepend' },
          ...fonts.map(
            (f): HtmlTagDescriptor => ({
              tag: 'link',
              attrs: { rel: 'preload', as: 'font', type: 'font/woff2', crossorigin: '', href: `${base}${f}` },
              injectTo: 'head',
            }),
          ),
        ]
        return tags
      },
    },
  }
}

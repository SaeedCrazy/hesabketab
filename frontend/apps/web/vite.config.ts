import tailwindcss from '@tailwindcss/vite'
import { VUE_DEFINES, hkHtml } from '@hk/ui/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'
import manifest from './package.json' with { type: 'json' }

/** برنامهٔ مستأجر، ردهٔ مرورگر A (D-27): Chrome و Edge ≥ ۱۱۱، Firefox ≥ ۱۲۸، Safari ≥ ۱۶٫۴ */
export const TIER_A = ['chrome111', 'edge111', 'firefox128', 'safari16.4']

/**
 * دکمه، فیلد، پنجره و مانند آن در یک فایل می‌آیند. جدا جدا سی فایل کوچک برای هر صفحه می‌شد و روی 4G هر کدام یک رفت‌وبرگشت در
 * صف اتصال‌ها می‌خواست. آنچه کمتر از سه جا به کار می‌رود کنار همان صفحه می‌ماند.
 */
const PARTS = {
  name: 'parts',
  test: /\/(?:packages\/ui\/src|apps\/web\/src\/(?:components|composables))\//u,
  minShareCount: 3,
}

/**
 * API و برنامه هم‌مبدأ هستند (D-03): کوکی `__Host-` فقط همین‌طور کار می‌کند. در توسعه و E2E، Vite جای Caddy را می‌گیرد و
 * `/api` را بی عوض کردن `Host` می‌فرستد، چون کسب‌وکار از همان نام میزبان شناخته می‌شود (`alborz.localhost`).
 */
const proxy = { '/api': { target: process.env.HK_API_ORIGIN ?? 'http://127.0.0.1:8000', changeOrigin: false } }

export default defineConfig({
  plugins: [vue(), tailwindcss(), hkHtml()],
  define: { ...VUE_DEFINES, __HK_VERSION__: JSON.stringify(manifest.version) },
  build: {
    target: TIER_A,
    cssTarget: TIER_A,
    sourcemap: false,
    assetsInlineLimit: 0,
    reportCompressedSize: false,
    rolldownOptions: { output: { codeSplitting: { groups: [PARTS] } } },
  },
  preview: { host: '127.0.0.1', port: 14730, strictPort: true, proxy },
  server: { host: '127.0.0.1', port: 5173, proxy },
})

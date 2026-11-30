import tailwindcss from '@tailwindcss/vite'
import { VUE_DEFINES, hkHtml } from '@hk/ui/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

/** برنامهٔ مستأجر، ردهٔ مرورگر A (D-27): Chrome و Edge ≥ ۱۱۱، Firefox ≥ ۱۲۸، Safari ≥ ۱۶٫۴ */
export const TIER_A = ['chrome111', 'edge111', 'firefox128', 'safari16.4']

export default defineConfig({
  plugins: [vue(), tailwindcss(), hkHtml()],
  define: VUE_DEFINES,
  build: {
    target: TIER_A,
    cssTarget: TIER_A,
    sourcemap: false,
    assetsInlineLimit: 0,
    reportCompressedSize: false,
  },
  preview: { host: '127.0.0.1', port: 41730, strictPort: true },
  server: { host: '127.0.0.1', port: 5173 },
})

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  plugins: [vue()],
  define: {
    __VUE_I18N_FULL_INSTALL__: false,
    __VUE_I18N_LEGACY_API__: false,
    __INTLIFY_PROD_DEVTOOLS__: false,
    __HK_VERSION__: JSON.stringify('2026.11.0'),
  },
  test: { include: ['test/**/*.spec.ts'], environment: 'happy-dom' },
})

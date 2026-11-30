import tailwindcss from '@tailwindcss/vite'
import { VUE_DEFINES, hkHtml } from '@hk/ui/vite'
import legacy from '@vitejs/plugin-legacy'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'
import { CHROME88_BROWSERSLIST, CHROME88_ESBUILD_TARGET, chrome88Css } from './compat/chrome88.ts'
import { MODERN_POLYFILLS } from './compat/polyfills.ts'

/**
 * صندوق (`/pos/`). دو build:
 * - `--mode compat` ← `dist/`: ردهٔ B، Chromium/WebView ≥ ۸۸ (D-27)، همان artifact که در همهٔ پوسته‌ها اجرا می‌شود
 *   (ADR 0005)؛ JS با هدف chrome88، polyfill گزینشی core-js با plugin-legacy (بی chunk قدیمی SystemJS)، CSS با
 *   `chrome88Css()`. اسکنر `scripts/compat/scan.ts` پس از build هر قابلیت ناسازگار را رد می‌کند.
 * - `--mode modern` ← `dist-modern/`: همان کد با هدف ردهٔ A، فقط برای سنجش هزینهٔ build سازگار و آزمون مقایسه‌ای.
 */
const TIER_A = ['chrome111', 'edge111', 'firefox128', 'safari16.4']

// دادهٔ caniuse-lite قفل‌شده عمداً «قدیمی» است (build آفلاین و تکرارپذیر؛ ۰۱ §۵-۱۵)
process.env.BROWSERSLIST_IGNORE_OLD_DATA ??= '1'

export default defineConfig(({ mode }) => {
  const compat = mode !== 'modern'
  return {
    base: '/pos/',
    plugins: [
      vue(),
      tailwindcss(),
      hkHtml(),
      ...(compat
        ? [
            legacy({
              renderLegacyChunks: false,
              modernTargets: CHROME88_BROWSERSLIST,
              modernPolyfills: [...MODERN_POLYFILLS],
            }),
            chrome88Css(),
          ]
        : []),
    ],
    define: VUE_DEFINES,
    build: {
      // در compat هدف JS را plugin-legacy از modernTargets (chrome >= 88) می‌گذارد
      ...(compat ? {} : { target: TIER_A }),
      cssTarget: compat ? CHROME88_ESBUILD_TARGET : TIER_A,
      outDir: compat ? 'dist' : 'dist-modern',
      sourcemap: false,
      assetsInlineLimit: 0,
      reportCompressedSize: false,
    },
    preview: { host: '127.0.0.1', port: compat ? 41740 : 41741, strictPort: true },
    server: { host: '127.0.0.1', port: 5174 },
  }
})

import { join } from 'node:path'
import { webJsChecks } from './apps/web/scripts/size-budget.ts'

// بودجهٔ ۰۱ §۵-۲۳-۹. JS برنامهٔ مستأجر از روی خروجی build شمرده می‌شود تا هیچ chunk تازه‌ای بی بودجه نماند.
const root = import.meta.dirname

export default [
  ...webJsChecks(join(root, 'apps/web/dist'), root),
  {
    name: 'web: total CSS (gzip) ≤ 40 KB',
    path: 'apps/web/dist/assets/*.css',
    gzip: true,
    limit: '40 KB',
  },
  {
    name: 'web: fonts, 4 woff2 weights (raw) ≤ 160 KB',
    path: 'apps/web/dist/assets/*.woff2',
    brotli: false,
    limit: '160 KB',
  },
  {
    name: 'pos (tier B, Chromium 88 build): total JS with polyfills (gzip) ≤ 450 KB',
    path: 'apps/pos/dist/assets/*.js',
    gzip: true,
    limit: '450 KB',
  },
  {
    name: 'pos (tier A reference build): total JS (gzip) ≤ 450 KB',
    path: 'apps/pos/dist-modern/assets/*.js',
    gzip: true,
    limit: '450 KB',
  },
  {
    name: 'pos (tier B): total CSS (gzip) ≤ 40 KB',
    path: 'apps/pos/dist/assets/*.css',
    gzip: true,
    limit: '40 KB',
  },
  {
    name: 'pos: fonts, 4 woff2 weights (raw) ≤ 160 KB',
    path: 'apps/pos/dist/assets/*.woff2',
    brotli: false,
    limit: '160 KB',
  },
]

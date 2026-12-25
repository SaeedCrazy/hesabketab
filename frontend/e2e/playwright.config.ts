import { defineConfig } from '@playwright/test'
import { otherChromium } from './stack/browser.ts'
import { PORTS } from './stack/ports.ts'

/**
 * E2E (۰۱ §۹-۶): Playwright 1.60، locale `fa-IR`، منطقهٔ زمانی تهران، روی خروجی build هر برنامه (vite preview).
 * برنامهٔ وب روی یک نصب زنده آزموده می‌شود: `stack/main.ts` پایگاه دادهٔ تازه، API، worker و کسب‌وکارهای نمونه را می‌سازد.
 * با `HK_E2E_REUSE=1` سرورهایی که خودتان بالا آورده‌اید به کار می‌روند (`pnpm --filter @hk/e2e dev` برای ساختن صفحه‌ها).
 */
const executablePath = otherChromium()
const reuseExistingServer = process.env.HK_E2E_REUSE === '1'

export default defineConfig({
  testDir: './specs',
  outputDir: './test-results',
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  workers: process.env.CI ? 2 : 4,
  reporter: [['list'], ['json', { outputFile: 'test-results/results.json' }]],
  timeout: 30_000,
  expect: { timeout: 7_000 },
  use: {
    locale: 'fa-IR',
    timezoneId: 'Asia/Tehran',
    viewport: { width: 1280, height: 800 },
    trace: 'retain-on-failure',
    ...(executablePath ? { launchOptions: { executablePath } } : {}),
  },
  projects: [
    { name: 'static', testMatch: /static\/.*\.spec\.ts/u },
    { name: 'web', testMatch: /web\/.*\.spec\.ts/u, use: { baseURL: `http://alborz.localhost:${String(PORTS.web)}` } },
    {
      name: 'pos-compat',
      testMatch: /pos\/.*\.spec\.ts/u,
      use: { baseURL: `http://127.0.0.1:${String(PORTS.posCompat)}/pos/` },
    },
    {
      name: 'pos-modern',
      testMatch: /pos\/.*\.spec\.ts/u,
      grepInvert: /@compat-only/u,
      use: { baseURL: `http://127.0.0.1:${String(PORTS.posModern)}/pos/` },
    },
  ],
  webServer: [
    {
      command: 'node stack/main.ts',
      url: `http://127.0.0.1:${String(PORTS.web)}/`,
      reuseExistingServer,
      timeout: 240_000,
      gracefulShutdown: { signal: 'SIGTERM', timeout: 20_000 }, // پایگاه داده و فرایندهای خودش را جمع می‌کند
    },
    {
      command: `pnpm exec vite preview --mode compat --port ${String(PORTS.posCompat)}`,
      cwd: '../apps/pos',
      url: `http://127.0.0.1:${String(PORTS.posCompat)}/pos/`,
      reuseExistingServer,
      timeout: 60_000,
    },
    {
      command: `pnpm exec vite preview --mode modern --port ${String(PORTS.posModern)}`,
      cwd: '../apps/pos',
      url: `http://127.0.0.1:${String(PORTS.posModern)}/pos/`,
      reuseExistingServer,
      timeout: 60_000,
    },
  ],
})

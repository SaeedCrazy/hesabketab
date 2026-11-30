import { existsSync } from 'node:fs'
import { chromium, defineConfig } from '@playwright/test'

/**
 * E2E (۰۱ §۹-۶): Playwright 1.60، locale `fa-IR`، منطقهٔ زمانی تهران، روی خروجی build هر برنامه (vite preview).
 * مرورگر: `HK_E2E_CHROMIUM`، وگرنه مرورگر بستهٔ همین نسخهٔ Playwright (از خزانهٔ ابزار با PLAYWRIGHT_DOWNLOAD_HOST)،
 * وگرنه Chromium پیش‌نصب محیط توسعه (`/opt/pw-browsers/chromium`).
 */
function chromiumExecutable(): string | undefined {
  if (process.env.HK_E2E_CHROMIUM) return process.env.HK_E2E_CHROMIUM
  if (existsSync(chromium.executablePath())) return undefined
  return ['/opt/pw-browsers/chromium'].find((p) => existsSync(p))
}

const executablePath = chromiumExecutable()

export const PORTS = { web: 41730, posCompat: 41740, posModern: 41741 } as const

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
    { name: 'web', testMatch: /web\/.*\.spec\.ts/u, use: { baseURL: `http://127.0.0.1:${String(PORTS.web)}` } },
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
      command: 'pnpm exec vite preview',
      cwd: '../apps/web',
      url: `http://127.0.0.1:${String(PORTS.web)}/`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      command: 'pnpm exec vite preview --mode compat',
      cwd: '../apps/pos',
      url: `http://127.0.0.1:${String(PORTS.posCompat)}/pos/`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      command: 'pnpm exec vite preview --mode modern',
      cwd: '../apps/pos',
      url: `http://127.0.0.1:${String(PORTS.posModern)}/pos/`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
})

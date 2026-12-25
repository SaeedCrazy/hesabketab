import { existsSync } from 'node:fs'
import { chromium } from '@playwright/test'

/**
 * مرورگری که باید به جای مرورگر بستهٔ Playwright اجرا شود: `HK_E2E_CHROMIUM`، یا Chromium پیش‌نصب محیط توسعه وقتی مرورگر
 * بسته (از خزانهٔ ابزار با PLAYWRIGHT_DOWNLOAD_HOST) نصب نیست.
 */
export function otherChromium(): string | undefined {
  if (process.env.HK_E2E_CHROMIUM) return process.env.HK_E2E_CHROMIUM
  if (existsSync(chromium.executablePath())) return undefined
  return ['/opt/pw-browsers/chromium'].find((path) => existsSync(path))
}

export const chromiumPath = (): string => otherChromium() ?? chromium.executablePath()

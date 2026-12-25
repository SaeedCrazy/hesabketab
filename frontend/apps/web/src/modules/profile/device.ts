const SYSTEMS: readonly (readonly [RegExp, string])[] = [
  [/Android/u, 'Android'],
  [/iPhone|iPad/u, 'iOS'],
  [/Windows/u, 'Windows'],
  [/Mac OS X/u, 'macOS'],
  [/Linux/u, 'Linux'],
]
// نام مرورگرهای دیگر هم در User-Agent کروم و سافاری هست؛ ترتیب از خاص به عام است
const BROWSERS: readonly (readonly [RegExp, string])[] = [
  [/Edg\//u, 'Edge'],
  [/OPR\//u, 'Opera'],
  [/Firefox\//u, 'Firefox'],
  [/Chrome\//u, 'Chrome'],
  [/Safari\//u, 'Safari'],
]

/** نام خوانای دستگاه از User-Agent؛ فقط برای این‌که کاربر دستگاه خودش را بشناسد، نه برای هیچ تصمیمی. */
export function deviceOf(agent: string | null): { browser: string; system: string } | null {
  if (agent === null) return null
  const browser = BROWSERS.find(([pattern]) => pattern.test(agent))?.[1]
  const system = SYSTEMS.find(([pattern]) => pattern.test(agent))?.[1]
  return browser === undefined || system === undefined ? null : { browser, system }
}

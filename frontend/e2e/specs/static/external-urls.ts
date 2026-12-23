/**
 * نشانی‌های بیرونی در یک فایل خروجی build (INV-ARCH-10). افزون بر `http(s)://` و `ws(s)://`، نشانی بی طرح (`//host`) هم
 * بار می‌شود: در ویژگی‌های HTML (`src`، `href`، `srcset`، …)، در `url()` و `@import` و در رشته‌های JS.
 */
const ABSOLUTE = /\b(?:https?|wss?):\/\/[^\s"'`)<>\\/][^\s"'`)<>\\]*/giu
/** ویژگی HTML یا SVG، از جمله بی نقل‌قول و هر عضو `srcset` */
const ATTRIBUTE = /[\w:-]+\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))/gu
const IN_ATTRIBUTE = /(?:^|[\s,;=])(\/\/[^\s,;"'/][^\s,;"']*)/gu
const IN_CSS = /(?:url\(\s*|@import\s+)["']?(\/\/[^\s"')/][^\s"')]*)/giu
const IN_STRING = /["'`](\/\/(?:[\w-]+\.)+[a-z]{2,}[^\s"'`<>\\]*)/giu

export function externalUrls(text: string, file: string): string[] {
  // `https:\/\/` در JSON و رشتهٔ JS همان نشانی است
  const plain = /\.(?:js|json|webmanifest)$/u.test(file) ? text.replaceAll('\\/', '/') : text
  const found = [...plain.matchAll(ABSOLUTE)].map((m) => m[0])
  if (/\.(?:html|svg)$/u.test(file)) {
    for (const [, a, b, c] of plain.matchAll(ATTRIBUTE))
      found.push(...[...(a ?? b ?? c ?? '').matchAll(IN_ATTRIBUTE)].map((m) => m[1] ?? ''))
  }
  if (/\.(?:html|svg|css|js)$/u.test(file)) found.push(...[...plain.matchAll(IN_CSS)].map((m) => m[1] ?? ''))
  if (/\.(?:js|json|webmanifest)$/u.test(file)) found.push(...[...plain.matchAll(IN_STRING)].map((m) => m[1] ?? ''))
  return [...new Set(found.map((u) => u.replace(/[.,;]+$/u, '')))]
}

/** تم تیره (پیش‌فرض ONE CAFE)، روشن و پرکنتراست (D-23 بند ۳) روی `<html data-theme>` */
export type Theme = 'dark' | 'light' | 'hc'

export const THEMES: readonly Theme[] = ['dark', 'light', 'hc']

export function isTheme(value: unknown): value is Theme {
  return value === 'dark' || value === 'light' || value === 'hc'
}

/** ترجیح سیستم: پرکنتراست ← hc، روشن ← light، وگرنه تیره */
export function preferredTheme(win: Pick<Window, 'matchMedia'> = window): Theme {
  if (win.matchMedia('(prefers-contrast: more)').matches) return 'hc'
  if (win.matchMedia('(prefers-color-scheme: light)').matches) return 'light'
  return 'dark'
}

export function applyTheme(theme: Theme, doc: Document = document): void {
  doc.documentElement.dataset.theme = theme
}

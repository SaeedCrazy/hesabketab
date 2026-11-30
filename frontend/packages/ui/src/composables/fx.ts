/**
 * liteMode (از ONE CAFE lib/motion.js): جلوه‌های تزئینی در reduced-motion، CPU ضعیف، saveData، پوستهٔ بومی و
 * همیشه در صندوق خاموش‌اند (D-23 بند ۶، ۰۱ §۵-۲۳-۱۱). WebGL، صدا و اثر اشاره‌گر در این بسته اصلاً نیست.
 */
export type FxMode = 'lite' | 'full'

interface NavigatorLike {
  hardwareConcurrency?: number
  userAgent?: string
  connection?: { saveData?: boolean }
}

export function detectFxMode(win: Pick<Window, 'matchMedia'> & { navigator: NavigatorLike } = window): FxMode {
  const reducedMotion = win.matchMedia('(prefers-reduced-motion: reduce)').matches
  const lowEnd = (win.navigator.hardwareConcurrency ?? 8) <= 4
  const saveData = win.navigator.connection?.saveData === true
  const nativeShell = (win.navigator.userAgent ?? '').includes('HesabKetab/')
  return reducedMotion || lowEnd || saveData || nativeShell ? 'lite' : 'full'
}

/** `<html data-fx>`؛ صندوق همیشه `lite` را می‌فرستد */
export function applyFxMode(mode: FxMode, doc: Document = document): void {
  doc.documentElement.dataset.fx = mode
}

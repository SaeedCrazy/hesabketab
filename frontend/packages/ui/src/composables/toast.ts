import { reactive } from 'vue'

/**
 * اعلان‌ها (از ONE CAFE lib/toast.js): موفقیت و اطلاع در ناحیهٔ `aria-live="polite"` و خطا در `assertive`
 * (۰۱ §۵-۲۳-۱۰). متن از i18n می‌آید (کلید پیام یا متن ترجمه‌شده). صدا ندارد. خطا تا بستن کاربر می‌ماند
 * (WCAG 2.2.1 زمان‌بندی قابل‌تنظیم).
 */
export type ToastKind = 'success' | 'info' | 'error'

export interface ToastItem {
  id: number
  kind: ToastKind
  message: string
  /** میلی‌ثانیه؛ ۰ یعنی تا بستن کاربر */
  timeout: number
}

export const toasts = reactive<ToastItem[]>([])
let nextId = 1

export function dismissToast(id: number): void {
  const index = toasts.findIndex((t) => t.id === id)
  if (index !== -1) toasts.splice(index, 1)
}

export function toast(message: string, kind: ToastKind = 'success', timeout?: number): number {
  const id = nextId++
  const ms = timeout ?? (kind === 'error' ? 0 : 5000)
  toasts.push({ id, kind, message, timeout: ms })
  if (ms > 0) setTimeout(() => dismissToast(id), ms)
  return id
}

export function clearToasts(): void {
  toasts.splice(0, toasts.length)
}

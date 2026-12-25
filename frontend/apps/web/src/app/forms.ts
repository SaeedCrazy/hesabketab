import { HkProblem } from '@hk/api-client'
import { nextTick } from 'vue'

/**
 * فوکوس پس از فرستادن فرم، یک‌جا برای همهٔ فرم‌ها: فرمی که ذخیره نشد کاربر را به نخستین فیلد نادرست می‌برد. در فرم بلند آن فیلد
 * بیرون از دید است و بی این، دکمهٔ ذخیره انگار کار نمی‌کرد (WCAG 3.3.1).
 */
let last: HTMLFormElement | null = null

export function focusFirstInvalid(root: ParentNode): boolean {
  const field = root.querySelector<HTMLElement>('[aria-invalid="true"]:not([disabled])')
  if (field === null) return false
  field.focus()
  field.scrollIntoView({ block: 'center' })
  return true
}

/** خطای خود فرم با همان رویداد `submit` دیده می‌شود: صفحه پیش از این شنونده آن را سنجیده است. */
export function followForms(on: Document = document): () => void {
  const onSubmit = (event: Event): void => {
    last = event.target instanceof HTMLFormElement ? event.target : null
    const form = last
    if (form !== null) void nextTick(() => focusFirstInvalid(form))
  }
  on.addEventListener('submit', onSubmit)
  return () => {
    on.removeEventListener('submit', onSubmit)
  }
}

/** خطایی که سرور برای یک فیلد داد. اگر کاربر در این فاصله به جای دیگری رفته، فوکوس از زیر دستش کشیده نمی‌شود. */
export function focusFieldError(error: unknown): void {
  const form = last
  if (!(error instanceof HkProblem) || form?.isConnected !== true) return
  void nextTick(() => {
    const at = document.activeElement
    if (at === null || at === document.body || form.contains(at)) focusFirstInvalid(form)
  })
}

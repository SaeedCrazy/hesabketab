import { nextTick, watch, type Ref } from 'vue'

/**
 * فرم چندگامی (شماره، سپس کد، سپس رمز تازه): با هر گام، فوکوس به نخستین فیلد همان گام می‌رود. دکمه‌ای که کاربر زده دیگر در صفحه
 * نیست و بی این، صفحه‌خوان ساکت می‌ماند و Tab از آغاز صفحه شروع می‌شد. در بار نخست کاری نمی‌کند.
 */
export function useStepFocus(root: Readonly<Ref<HTMLElement | null>>, step: () => unknown): void {
  watch(step, () => {
    void nextTick(() => {
      const at = root.value
      if (at === null || at.contains(document.activeElement)) return
      const field = at.querySelector<HTMLElement>('input:not([disabled]), select:not([disabled])')
      ;(field ?? at.querySelector<HTMLElement>('a[href], button:not([disabled])'))?.focus()
    })
  })
}

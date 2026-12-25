import { nextTick, onScopeDispose, ref, type Ref } from 'vue'
import type { Router } from 'vue-router'

/** کمتر از این دیده نمی‌شود؛ نواری که یک لحظه می‌آید و می‌رود فقط حواس را پرت می‌کند */
const SHOW_MS = 300
const SLOW_MS = 6000

export interface Navigation {
  /** صفحه‌ای که دیر کرده است؛ null یعنی چیزی برای نشان دادن نیست */
  readonly opening: Readonly<Ref<string | null>>
  readonly slow: Readonly<Ref<boolean>>
  /** آخرین صفحه‌ای که باز شد، برای ناحیهٔ زندهٔ صفحه‌خوان */
  readonly announced: Readonly<Ref<string>>
  /** صفحهٔ تازه سوار شد */
  readonly arrived: () => void
}

/**
 * رفتن از یک صفحه به صفحهٔ دیگر، همان‌طور که مرورگر در پیوند معمولی می‌کند: تا فایل صفحه برسد نشانه‌ای هست، و پس از آن عنوانش
 * خوانده می‌شود و فوکوس به آغاز محتوا می‌رود. بی این، فوکوس روی پیوندی می‌ماند که دیگر در صفحه نیست (WCAG 2.4.3 و 4.1.3).
 */
export function useNavigation(router: Router, title: () => string): Navigation {
  const opening = ref<string | null>(null)
  const slow = ref(false)
  const announced = ref('')
  const timers: ReturnType<typeof setTimeout>[] = []
  let arriving = false

  function stop(): void {
    for (const timer of timers.splice(0)) clearTimeout(timer)
    opening.value = null
    slow.value = false
  }
  const off = [
    router.beforeEach((to) => {
      stop()
      timers.push(
        setTimeout(() => (opening.value = to.path), SHOW_MS),
        setTimeout(() => (slow.value = true), SLOW_MS),
      )
    }),
    router.afterEach((to, from, failure) => {
      stop()
      // نخستین صفحه را خود مرورگر می‌خواند، و عوض شدن پارامتر پرسش صفحهٔ تازه نیست
      if (failure === undefined && from.matched.length > 0 && to.path !== from.path) arriving = true
    }),
    router.onError(stop),
  ]
  onScopeDispose(() => {
    stop()
    for (const remove of off) remove()
  })

  function arrived(): void {
    if (!arriving) return
    arriving = false
    announced.value = title()
    void nextTick(focusContent)
  }
  return { opening, slow, announced, arrived }
}

/** صفحه‌ای که خودش فیلد نخستش را فوکوس کرده، و پنجرهٔ باز روی صفحه، دست نمی‌خورند. */
function focusContent(): void {
  const main = document.querySelector<HTMLElement>('main')
  if (main === null || main.contains(document.activeElement) || document.querySelector('[aria-modal="true"]')) return
  main.tabIndex = -1
  main.focus({ preventScroll: true })
}

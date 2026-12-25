import { nextTick, onBeforeUnmount, watch, type Ref } from 'vue'

const FOCUSABLE =
  'a[href], area[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"]), [contenteditable="true"]'

export function focusableWithin(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
    (el) => !el.hasAttribute('inert') && el.getClientRects().length > 0,
  )
}

/** پنجره‌های باز، از پایین به بالا. فقط بالایی به Tab و Esc پاسخ می‌دهد؛ وگرنه پنجرهٔ ورود، فرم زیر خودش را می‌بست. */
const stack: symbol[] = []

/**
 * تلهٔ فوکوس برای پنجرهٔ modal (۰۱ §۵-۲۳-۱۰): Tab و Shift+Tab درون ظرف می‌چرخند، با باز شدن فوکوس به اولین عنصر
 * (یا `initialFocus`) می‌رود و پس از بسته شدن به عنصر قبلی برمی‌گردد. ONE CAFE این را نداشت.
 */
export function useFocusTrap(
  container: Ref<HTMLElement | null>,
  active: Ref<boolean>,
  initialFocus?: Ref<HTMLElement | null>,
): { isTopmost: () => boolean } {
  const self = Symbol('modal')
  const isTopmost = (): boolean => stack[stack.length - 1] === self // «at» در Chromium 88 نیست
  const leave = (): void => {
    const at = stack.indexOf(self)
    if (at >= 0) stack.splice(at, 1)
    document.body.classList.toggle('overflow-hidden', stack.length > 0)
  }
  let previous: HTMLElement | null = null
  const giveBack = (): void => {
    leave()
    document.removeEventListener('keydown', onKeydown, true)
    if (previous?.isConnected) previous.focus()
    previous = null
  }

  const onKeydown = (event: KeyboardEvent) => {
    if (event.key !== 'Tab' || !container.value || !isTopmost()) return
    const items = focusableWithin(container.value)
    if (items.length === 0) {
      event.preventDefault()
      container.value.focus()
      return
    }
    const first = items[0]
    const last = items[items.length - 1]
    const current = document.activeElement
    if (event.shiftKey && (current === first || !container.value.contains(current))) {
      event.preventDefault()
      last?.focus()
    } else if (!event.shiftKey && (current === last || !container.value.contains(current))) {
      event.preventDefault()
      first?.focus()
    }
  }

  watch(
    active,
    async (on) => {
      if (on) {
        stack.push(self)
        document.body.classList.add('overflow-hidden')
        previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
        document.addEventListener('keydown', onKeydown, true)
        await nextTick()
        const target =
          initialFocus?.value ?? (container.value ? (focusableWithin(container.value)[0] ?? container.value) : null)
        target?.focus()
      } else {
        giveBack()
      }
    },
    // post: دکمه‌ای که پشت پنجره inert بود تا پس از به‌روز شدن صفحه فوکوس نمی‌گیرد
    { immediate: true, flush: 'post' },
  )

  // پنجره‌ای که با v-if از صفحه برداشته می‌شود هم فوکوس را به دکمه‌ای که بازش کرد برمی‌گرداند
  onBeforeUnmount(giveBack)
  return { isTopmost }
}

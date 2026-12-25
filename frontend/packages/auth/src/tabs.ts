/** پیام «نشست عوض شد» به زبانه‌های دیگر؛ هیچ داده‌ای در پیام نیست و هر زبانه خودش از سرور می‌پرسد. */
export const SESSION_CHANNEL = 'hk.session'

let channel: BroadcastChannel | undefined

function open(): BroadcastChannel | undefined {
  if (typeof BroadcastChannel === 'undefined') return undefined
  channel ??= new BroadcastChannel(SESSION_CHANNEL)
  return channel
}

export function announceSession(): void {
  open()?.postMessage('changed')
}

export interface TabWatcher {
  /** زبانهٔ دیگری همین حالا وارد یا خارج شد */
  changed: () => void
  /** زبانه پس از مدتی دوباره دیده شد؛ شاید نشست در این فاصله تمام شده باشد */
  seen: () => void
}

export function watchOtherTabs({ changed, seen }: TabWatcher, everyMs = 60_000): () => void {
  let last = Date.now()
  const look = (): void => {
    if (document.visibilityState !== 'visible' || Date.now() - last <= everyMs) return
    last = Date.now()
    seen()
  }
  const listening = open()
  listening?.addEventListener('message', changed)
  document.addEventListener('visibilitychange', look)
  return () => {
    listening?.removeEventListener('message', changed)
    document.removeEventListener('visibilitychange', look)
  }
}

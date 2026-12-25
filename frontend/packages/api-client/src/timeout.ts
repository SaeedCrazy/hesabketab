import type { HkFetch } from './retry.ts'

/** بیشینهٔ انتظار برای یک پاسخ. از سقف دستورهای SQL سرور بیشتر است، پس درخواستی که از این گذشته دیگر پاسخی نخواهد آورد. */
export const RESPONSE_LIMIT_S = 30

const TIMEOUT = 'TimeoutError'

export const isTimeout = (error: unknown): boolean => error instanceof Error && error.name === TIMEOUT

/**
 * درخواستی که پاسخش نمی‌رسد (شبکهٔ موبایلی که بی خبر قطع شده) پس از این مدت بسته می‌شود تا فرم برای همیشه منتظر نماند. متن JSON هم در
 * همین مهلت باید کامل برسد؛ بارگیری فایل فقط تا سرآیندها.
 */
export function withTimeout(send: HkFetch, seconds = RESPONSE_LIMIT_S): HkFetch {
  return async (request) => {
    const limit = new AbortController()
    const forward = (): void => limit.abort(request.signal.reason)
    if (request.signal.aborted) forward()
    else request.signal.addEventListener('abort', forward, { once: true })
    const timer = setTimeout(() => limit.abort(new DOMException('no answer from the server', TIMEOUT)), seconds * 1000)
    try {
      const response = await send(new Request(request, { signal: limit.signal }))
      if (response.headers.get('Content-Type')?.includes('json') === true) await response.clone().arrayBuffer()
      return response
    } finally {
      clearTimeout(timer)
    }
  }
}

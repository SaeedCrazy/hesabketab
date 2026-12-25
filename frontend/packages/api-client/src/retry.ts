import { retryAfter } from './problem.ts'
import { isTimeout } from './timeout.ts'

/** `openapi-fetch` همیشه یک `Request` آماده می‌دهد؛ گزینهٔ دوم فقط برای زیر Node است. */
export type HkFetch = (request: Request) => Promise<Response>

export interface RetryPolicy {
  /** بیشینهٔ تلاش، با تلاش نخست. */
  readonly attempts: number
  /** سرور اگر بیش از این (ثانیه) مهلت بخواهد، خطا به کاربر می‌رسد. */
  readonly maxDelay: number
  readonly sleep: (seconds: number, signal: AbortSignal) => Promise<void>
}

const SAFE_TO_REPEAT = new Set(['GET', 'HEAD', 'OPTIONS', 'PUT', 'DELETE'])

export const DEFAULT_RETRY: RetryPolicy = { attempts: 3, maxDelay: 10, sleep: pause }

function pause(seconds: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const stop = (): void => {
      clearTimeout(timer)
      reject(signal.reason as Error)
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', stop)
      resolve()
    }, seconds * 1000)
    if (signal.aborted) stop()
    else signal.addEventListener('abort', stop, { once: true })
  })
}

/** ثانیه تا تلاش بعد؛ undefined یعنی این پاسخ نهایی است. */
function delayOf(response: Response, keyed: boolean): number | undefined {
  // 409 با Retry-After یعنی درخواست نخست همین کلید هنوز در جریان است؛ تلاش بعد پاسخ همان را می‌گیرد
  if (response.status === 429 || response.status === 503 || (response.status === 409 && keyed)) {
    return retryAfter(response.headers)
  }
  return undefined
}

/**
 * تکرار 429 و 503 طبق `Retry-After` و تکرار قطعی شبکه، فقط وقتی تکرار اثر دوم ندارد: متد idempotent است یا
 * `Idempotency-Key` دارد. همهٔ تلاش‌ها همان درخواست و همان کلیدند (INV-IDEM-01).
 */
export function withRetry(send: HkFetch, policy: RetryPolicy): HkFetch {
  return async (request) => {
    const keyed = request.headers.has('Idempotency-Key')
    if (!keyed && !SAFE_TO_REPEAT.has(request.method)) return send(request)
    for (let attempt = 1; ; attempt += 1) {
      const last = attempt >= policy.attempts
      let delay: number | undefined
      let failure: unknown
      let response: Response | undefined
      try {
        response = await send(last ? request : request.clone())
        delay = delayOf(response, keyed)
      } catch (error) {
        failure = error
        // پاسخی نرسید: ۱، ۲، … ثانیه. کسی که همهٔ مهلت را منتظر مانده خودش می‌گوید دوباره برود یا نه
        delay = isTimeout(error) ? undefined : 2 ** (attempt - 1)
      }
      if (last || request.signal.aborted || delay === undefined || delay > policy.maxDelay) {
        if (response === undefined) throw failure
        return response
      }
      await policy.sleep(delay, request.signal)
    }
  }
}

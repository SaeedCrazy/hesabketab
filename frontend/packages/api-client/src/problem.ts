import { ERROR_CODES, type ErrorCode } from './generated/error-codes.ts'

/** یک خطای فیلد؛ `pointer` نشانی JSON Pointer در بدنهٔ درخواست است و خطای کل بدنه رشتهٔ خالی دارد. */
export interface ProblemItem {
  readonly pointer: string
  readonly code: string
  readonly detail: string
}

/** آیا سرور کدی فرستاده که این نسخهٔ کلاینت می‌شناسد؟ کد ناشناخته خطا نیست: سرور ممکن است تازه‌تر باشد. */
export function isErrorCode(value: string): value is ErrorCode {
  return Object.hasOwn(ERROR_CODES, value)
}

const PROBLEM_TYPE = /^application\/problem\+json\b/i

type Json = Record<string, unknown>

const isObject = (value: unknown): value is Json => typeof value === 'object' && value !== null && !Array.isArray(value)
const text = (value: unknown): string | undefined => (typeof value === 'string' ? value : undefined)

function items(value: unknown): ProblemItem[] {
  if (!Array.isArray(value)) return []
  return value.filter(isObject).map((item) => ({
    pointer: text(item['pointer']) ?? '',
    code: text(item['code']) ?? '',
    detail: text(item['detail']) ?? '',
  }))
}

/** ثانیه تا تلاش بعد، از `Retry-After` به شکل عدد یا تاریخ HTTP. */
export function retryAfter(headers: Headers, now: number = Date.now()): number | undefined {
  const value = headers.get('Retry-After')?.trim()
  if (value === undefined || value === '') return undefined
  if (/^\d+$/.test(value)) return Number(value)
  const at = Date.parse(value)
  return Number.isNaN(at) ? undefined : Math.max(0, (at - now) / 1000)
}

/**
 * پاسخ خطای API (RFC 9457). `code` پایدار است و متن از `errors.<code>` در `@hk/i18n` می‌آید؛ `title` و `detail` متن آمادهٔ
 * سرور به زبان درخواست‌اند. پاسخی که problem+json نیست (صفحهٔ خطای پروکسی) کد `http.<status>` می‌گیرد.
 */
export class HkProblem extends Error {
  override readonly name = 'HkProblem'
  readonly status: number
  readonly code: ErrorCode | (string & {})
  readonly title: string
  readonly detail: string
  readonly params: Readonly<Record<string, unknown>>
  readonly errors: readonly ProblemItem[]
  readonly errorsTruncated: boolean
  readonly retryable: boolean
  readonly retryAfter: number | undefined
  readonly requestId: string | undefined
  readonly traceId: string | undefined

  constructor(response: Response, body: Json = {}) {
    const code = text(body['code']) ?? `http.${response.status}`
    const title = text(body['title']) ?? response.statusText
    super(`${response.status} ${code}`)
    this.status = response.status
    this.code = code
    this.title = title
    this.detail = text(body['detail']) ?? title
    this.params = isObject(body['params']) ? body['params'] : {}
    this.errors = items(body['errors'])
    this.errorsTruncated = body['errors_truncated'] === true
    this.retryable = body['retryable'] === true
    this.retryAfter = retryAfter(response.headers)
    this.requestId = response.headers.get('X-Request-Id') ?? undefined
    this.traceId = text(body['trace_id'])
  }

  /** `if (problem.is('core.concurrency.stale')) …` */
  is(...codes: ErrorCode[]): boolean {
    return codes.some((code) => code === this.code)
  }

  static async from(response: Response): Promise<HkProblem> {
    if (!PROBLEM_TYPE.test(response.headers.get('Content-Type') ?? '')) return new HkProblem(response)
    try {
      const body: unknown = await response.json()
      return new HkProblem(response, isObject(body) ? body : {})
    } catch {
      return new HkProblem(response) // پاسخ بریده
    }
  }
}

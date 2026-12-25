import createClient, { type Middleware } from 'openapi-fetch'
import { OPERATIONS } from './generated/operations.ts'
import type { paths } from './generated/schema.d.ts'
import { HkProblem } from './problem.ts'
import { DEFAULT_RETRY, withRetry, type HkFetch, type RetryPolicy } from './retry.ts'
import type { HkClient } from './typed.ts'
import { uuid7 } from './uuid.ts'

/** `X-HK-Client: <app>/<version> (<platform>; <flavor>)`؛ سرور با آن کمینهٔ نسخه را می‌سنجد (426). */
export interface HkClientInfo {
  readonly app: string
  readonly version: string
  readonly platform?: string
  readonly flavor?: string
}

export interface OperationPolicy {
  readonly method: string
  readonly path: string
  readonly idempotency: 'required' | 'optional' | 'none'
}

export interface HkClientOptions {
  readonly client: HkClientInfo
  /** پیش‌فرض خالی است: همان دامنهٔ برنامه، چون نشست با کوکی `__Host-` است. */
  readonly baseUrl?: string
  readonly locale?: () => string
  /** مقدار کوکی CSRF؛ کلاینت بی مرورگر (توکن دستگاه) آن را نمی‌دهد و چیزی فرستاده نمی‌شود. */
  readonly csrfToken?: () => string | undefined
  readonly fetch?: HkFetch
  readonly retry?: Partial<RetryPolicy>
  readonly operations?: Readonly<Record<string, OperationPolicy>>
}

const CSRF_COOKIE = '__Host-hk_csrf'
const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS'])

/** توکن CSRF این مرورگر؛ کوکی آن را جاوااسکریپت می‌خواند، ولی کوکی نشست را نه. */
export function csrfFromCookie(): string | undefined {
  if (typeof document === 'undefined') return undefined
  for (const pair of document.cookie.split('; ')) {
    const [name, ...value] = pair.split('=')
    if (name === CSRF_COOKIE) return value.join('=')
  }
  return undefined
}

function clientHeader({ app, version, platform, flavor }: HkClientInfo): string {
  const details = [platform, flavor].filter((part) => part !== undefined)
  return `${app}/${version}${details.length > 0 ? ` (${details.join('; ')})` : ''}`
}

function identify(options: HkClientOptions): Middleware {
  const client = clientHeader(options.client)
  return {
    onRequest({ request }) {
      request.headers.set('X-HK-Client', client)
      request.headers.set('X-Request-Id', uuid7())
      const locale = options.locale?.()
      if (locale !== undefined) request.headers.set('Accept-Language', locale)
    },
  }
}

function csrf(token: () => string | undefined): Middleware {
  return {
    onRequest({ request }) {
      if (SAFE_METHODS.has(request.method)) return
      const value = token()
      if (value !== undefined) request.headers.set('X-HK-CSRF', value)
    },
  }
}

/** کلید خودکار برای عملیات اجباری. فرم مالی کلید خود را می‌دهد تا کلیک دوباره هم همان کلید باشد. */
function idempotency(operations: Readonly<Record<string, OperationPolicy>>): Middleware {
  const required = new Set(
    Object.values(operations)
      .filter((operation) => operation.idempotency === 'required')
      .map((operation) => `${operation.method} ${operation.path}`),
  )
  return {
    onRequest({ request, schemaPath }) {
      if (required.has(`${request.method} ${schemaPath}`) && !request.headers.has('Idempotency-Key')) {
        request.headers.set('Idempotency-Key', uuid7())
      }
    },
  }
}

const problems: Middleware = {
  async onResponse({ response }) {
    if (!response.ok) throw await HkProblem.from(response)
  },
}

/** کلاینت نوع‌دار API. پاسخ خطا `HkProblem` پرتاب می‌کند، پس `data` پاسخ موفق همیشه نوع خودش را دارد. */
export function createHkClient<Paths extends object = paths>(options: HkClientOptions): HkClient<Paths> {
  const send: HkFetch = options.fetch ?? ((request) => globalThis.fetch(request))
  const client = createClient<Paths>({
    baseUrl: options.baseUrl ?? '',
    credentials: 'include',
    fetch: withRetry(send, { ...DEFAULT_RETRY, ...options.retry }),
  })
  client.use(
    identify(options),
    csrf(options.csrfToken ?? csrfFromCookie),
    idempotency(options.operations ?? OPERATIONS),
    problems,
  )
  return client as unknown as HkClient<Paths>
}

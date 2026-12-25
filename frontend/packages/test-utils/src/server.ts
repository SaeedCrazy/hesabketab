import type { HkFetch } from '@hk/api-client'

export interface FakeCall {
  readonly method: string
  /** نسبی به `/api/v1` */
  readonly path: string
  readonly params: Readonly<Record<string, string>>
  readonly query: URLSearchParams
  readonly headers: Headers
  readonly body: unknown
}

export type Reply = Response | object | null | ((call: FakeCall) => Reply | Promise<Reply>)

/** پاسخ خطای API به شکل RFC 9457 */
export function problem(
  status: number,
  code: string,
  extra: Record<string, unknown> = {},
  headers: Record<string, string> = {},
): Response {
  const body = { type: `/api/v1/meta/errors/${code}`, title: code, status, detail: code, code, params: {}, ...extra }
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/problem+json', ...headers },
  })
}

/**
 * API ساختگی برای آزمون واحد. پاسخ هر مسیر با `on('GET /me', …)` داده می‌شود؛ درخواستی که پاسخش تعریف نشده آزمون را می‌شکند.
 */
interface Route {
  readonly method: string
  readonly pattern: RegExp
  readonly names: readonly string[]
  readonly reply: Reply
}

export class FakeServer {
  readonly calls: FakeCall[] = []
  readonly #routes: Route[] = []
  #behind: readonly Route[] = []

  /** پاسخ‌های پیش‌فرض، برای مسیری که خود این سرور نمی‌شناسد */
  fallback(server: FakeServer): this {
    this.#behind = server.#routes
    return this
  }

  /** `/core/roles/:id`؛ آخرین تعریف یک مسیر برنده است. */
  on(route: string, reply: Reply): this {
    const [method = '', path = ''] = route.split(' ')
    const names = [...path.matchAll(/:(\w+)/gu)].map((match) => match[1] ?? '')
    const pattern = new RegExp(`^${path.replaceAll(/:\w+/gu, '([^/]+)')}$`, 'u')
    this.#routes.unshift({ method, pattern, names, reply })
    return this
  }

  called(route: string): FakeCall[] {
    const [method, path] = route.split(' ')
    return this.calls.filter((call) => call.method === method && call.path === path)
  }

  readonly fetch: HkFetch = async (request) => {
    const url = new URL(request.url)
    const path = url.pathname.replace(/^\/api\/v1/u, '')
    const text = request.method === 'GET' ? '' : await request.text()
    const known = [...this.#routes, ...this.#behind]
    const found = known.find((route) => route.method === request.method && route.pattern.test(path))
    const values = found?.pattern.exec(path)?.slice(1) ?? []
    const call: FakeCall = {
      method: request.method,
      path,
      params: Object.fromEntries((found?.names ?? []).map((name, index) => [name, values[index] ?? ''])),
      query: url.searchParams,
      headers: new Headers(request.headers),
      body: text === '' ? undefined : (JSON.parse(text) as unknown),
    }
    this.calls.push(call)
    if (found === undefined) throw new Error(`no fake answer for ${request.method} ${path}`)
    let reply = found.reply
    while (typeof reply === 'function') reply = await (reply as (call: FakeCall) => Reply | Promise<Reply>)(call)
    if (reply instanceof Response) return reply.clone()
    return reply === null ? new Response(null, { status: 204 }) : Response.json(reply)
  }
}

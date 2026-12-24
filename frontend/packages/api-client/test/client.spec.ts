import { afterEach, describe, expect, it, vi } from 'vitest'
import { HkProblem, createHkClient, isErrorCode, type HkClientOptions, type OperationPolicy } from '../src/index.ts'

/** قراردادی کوچک با همان شکلی که backend می‌سازد؛ مسیرهای واقعی در schema.spec.ts سنجیده می‌شوند. */
interface Paths {
  '/api/v1/ledger/journals': {
    post: { requestBody: { content: { 'application/json': { amount: string } } }; responses: Ok }
    get: { responses: Ok }
  }
  '/api/v1/core/profile': {
    post: { requestBody: { content: { 'application/json': { name: string } } }; responses: Ok }
    put: { requestBody: { content: { 'application/json': { name: string } } }; responses: Ok }
  }
}
type Ok = { 200: { content: { 'application/json': { id: string } } } }

const OPERATIONS: Record<string, OperationPolicy> = {
  ledger_journal_post: { method: 'POST', path: '/api/v1/ledger/journals', idempotency: 'required' },
  ledger_journal_list: { method: 'GET', path: '/api/v1/ledger/journals', idempotency: 'none' },
  core_profile_create: { method: 'POST', path: '/api/v1/core/profile', idempotency: 'optional' },
}
const UUID7 = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/

const json = (status: number, body: unknown, headers: Record<string, string> = {}): Response =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', ...headers } })
const problem = (status: number, body: Record<string, unknown>, headers: Record<string, string> = {}): Response =>
  json(status, { status, ...body }, { 'Content-Type': 'application/problem+json', ...headers })
const ok = (): Response => json(200, { id: 'a' })

interface Sent {
  readonly request: Request
  readonly body: string
}

/** سروری که پاسخ‌ها را به ترتیب می‌دهد؛ `Error` یعنی قطع شبکه. */
function harness(answers: (Response | Error)[], options: Partial<HkClientOptions> = {}) {
  const sent: Sent[] = []
  const slept: number[] = []
  const client = createHkClient<Paths>({
    client: { app: 'web', version: '2026.11.0' },
    baseUrl: 'https://acme.example',
    operations: OPERATIONS,
    csrfToken: () => 'csrf-token',
    fetch: async (request) => {
      sent.push({ request, body: await request.text() })
      const answer = answers.shift()
      if (answer === undefined) throw new Error('unexpected request')
      if (answer instanceof Error) throw answer
      return answer
    },
    retry: {
      sleep: (seconds) => {
        slept.push(seconds)
        return Promise.resolve()
      },
    },
    ...options,
  })
  const header = (name: string): (string | null)[] => sent.map(({ request }) => request.headers.get(name))
  return { client, sent, slept, header }
}

const journal = { body: { amount: '1500000' } }

afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('headers of every request', () => {
  it('names the client, the request and the language, and sends cookies', async () => {
    const { client, sent, header } = harness([ok()], {
      client: { app: 'pos', version: '2027.3.1', platform: 'android', flavor: 'psp-sep' },
      locale: () => 'en',
    })
    const { data } = await client.GET('/api/v1/ledger/journals')
    expect(data).toEqual({ id: 'a' })
    expect(header('X-HK-Client')).toEqual(['pos/2027.3.1 (android; psp-sep)'])
    expect(header('X-Request-Id')[0]).toMatch(UUID7)
    expect(header('Accept-Language')).toEqual(['en'])
    expect(sent[0]?.request.credentials).toBe('include')
  })
  it('sends the CSRF token with unsafe methods only', async () => {
    const { client, header } = harness([ok(), ok()])
    await client.GET('/api/v1/ledger/journals')
    await client.POST('/api/v1/core/profile', { body: { name: 'x' } })
    expect(header('X-HK-CSRF')).toEqual([null, 'csrf-token'])
  })
  it('reads the CSRF token from the __Host- cookie of the browser', async () => {
    vi.stubGlobal('document', { cookie: 'hk_csrf=forged; __Host-hk_csrf=a=b; theme=dark' })
    const { client, header } = harness([ok()], { csrfToken: undefined } as unknown as Partial<HkClientOptions>)
    await client.POST('/api/v1/core/profile', { body: { name: 'x' } })
    expect(header('X-HK-CSRF')).toEqual(['a=b'])
  })
  it('sends no CSRF header without a cookie (device token)', async () => {
    const { client, header } = harness([ok()], { csrfToken: undefined } as unknown as Partial<HkClientOptions>)
    await client.POST('/api/v1/core/profile', { body: { name: 'x' } })
    expect(header('X-HK-CSRF')).toEqual([null])
  })
})

describe('Idempotency-Key', () => {
  it('is made only for operations that require it', async () => {
    const { client, header } = harness([ok(), ok(), ok(), ok()])
    await client.POST('/api/v1/ledger/journals', journal)
    await client.POST('/api/v1/ledger/journals', journal)
    await client.POST('/api/v1/core/profile', { body: { name: 'x' } })
    await client.GET('/api/v1/ledger/journals')
    const [first, second, ...others] = header('Idempotency-Key')
    expect(first).toMatch(UUID7)
    expect(second).toMatch(UUID7)
    expect(first).not.toBe(second)
    expect(others).toEqual([null, null])
  })
  it('keeps the key the form gave', async () => {
    const { client, header } = harness([ok()])
    await client.POST('/api/v1/ledger/journals', { ...journal, headers: { 'Idempotency-Key': 'form-0123456789abc' } })
    expect(header('Idempotency-Key')).toEqual(['form-0123456789abc'])
  })
  it('stays the same, with the same body, on every retry', async () => {
    const { client, sent, slept, header } = harness([
      new TypeError('network'),
      problem(409, { code: 'core.idempotency.in_progress', retryable: true }, { 'Retry-After': '2' }),
      json(200, { id: 'a' }, { 'Idempotent-Replayed': 'true' }),
    ])
    const { data, response } = await client.POST('/api/v1/ledger/journals', journal)
    expect(data).toEqual({ id: 'a' })
    expect(response.headers.get('Idempotent-Replayed')).toBe('true')
    expect(new Set(header('Idempotency-Key')).size).toBe(1)
    expect(sent.map(({ body }) => body)).toEqual(Array(3).fill('{"amount":"1500000"}'))
    expect(slept).toEqual([1, 2])
  })
})

describe('retry', () => {
  const busy = (): Response => problem(503, { code: 'core.service.unavailable' }, { 'Retry-After': '3' })

  it('waits as long as the server asks and gives up after three attempts', async () => {
    const { client, sent, slept } = harness([busy(), busy(), busy()])
    await expect(client.GET('/api/v1/ledger/journals')).rejects.toMatchObject({ status: 503, retryAfter: 3 })
    expect([sent.length, slept]).toEqual([3, [3, 3]])
  })
  it('never repeats an unsafe request without a key', async () => {
    const limited = harness([problem(429, { code: 'core.rate_limit.exceeded' }, { 'Retry-After': '1' })])
    await expect(limited.client.POST('/api/v1/core/profile', { body: { name: 'x' } })).rejects.toBeInstanceOf(HkProblem)
    const broken = harness([new TypeError('network')])
    await expect(broken.client.POST('/api/v1/core/profile', { body: { name: 'x' } })).rejects.toThrow('network')
    expect([limited.sent.length, broken.sent.length]).toEqual([1, 1])
  })
  it('repeats PUT, which has no second effect', async () => {
    const { client, sent } = harness([new TypeError('network'), ok()])
    await client.PUT('/api/v1/core/profile', { body: { name: 'x' } })
    expect(sent.length).toBe(2)
  })
  it.each([
    ['an answer without Retry-After', problem(503, { code: 'core.service.unavailable' })],
    ['a delay longer than the user should wait', problem(429, {}, { 'Retry-After': '900' })],
    ['a conflict that is final', problem(409, { code: 'core.conflict.duplicate' })],
    ['a server error', problem(500, { code: 'core.internal.unexpected' })],
  ])('does not repeat %s', async (_, answer) => {
    const { client, sent } = harness([answer])
    await expect(client.POST('/api/v1/ledger/journals', journal)).rejects.toBeInstanceOf(HkProblem)
    expect(sent.length).toBe(1)
  })
  it('throws the last network error', async () => {
    const { client, slept } = harness([new TypeError('one'), new TypeError('two'), new TypeError('three')])
    await expect(client.GET('/api/v1/ledger/journals')).rejects.toThrow('three')
    expect(slept).toEqual([1, 2])
  })
  it('stops waiting when the caller aborts', async () => {
    const { client, sent } = harness([busy(), ok()], { retry: {} })
    const controller = new AbortController()
    const answer = client.GET('/api/v1/ledger/journals', { signal: controller.signal })
    setTimeout(() => {
      controller.abort(new Error('left the page'))
    }, 20)
    await expect(answer).rejects.toThrow('left the page')
    expect(sent.length).toBe(1)
  })
  it('really waits between two attempts', async () => {
    vi.useFakeTimers()
    const { client, sent } = harness([busy(), ok()], { retry: {} })
    const answer = client.GET('/api/v1/ledger/journals')
    await vi.advanceTimersByTimeAsync(2900)
    expect(sent.length).toBe(1)
    await vi.advanceTimersByTimeAsync(200)
    await expect(answer).resolves.toMatchObject({ data: { id: 'a' } })
  })
})

describe('HkProblem', () => {
  const failing = async (answer: Response): Promise<HkProblem> => {
    const { client } = harness([answer], { retry: { attempts: 1 } })
    const error: unknown = await client.GET('/api/v1/ledger/journals').then(
      () => undefined,
      (reason: unknown) => reason,
    )
    if (!(error instanceof HkProblem)) throw new Error('expected a problem')
    return error
  }

  it('carries the typed code, the parameters and the field errors', async () => {
    const error = await failing(
      problem(
        422,
        {
          code: 'core.validation.failed',
          title: 'چند خانه درست پر نشده است',
          detail: 'x',
          params: { limit: 5 },
          errors: [{ pointer: '/lines/2/credit', code: 'core.field.invalid', detail: 'y' }, 'junk', { pointer: 1 }],
          errors_truncated: true,
          retryable: false,
          trace_id: 't1',
        },
        { 'X-Request-Id': 'r1' },
      ),
    )
    expect(error.is('core.validation.failed')).toBe(true)
    expect(error.is('core.concurrency.stale', 'core.auth.forbidden')).toBe(false)
    expect(isErrorCode(error.code)).toBe(true)
    expect(error).toMatchObject({
      message: '422 core.validation.failed',
      title: 'چند خانه درست پر نشده است',
      params: { limit: 5 },
      errors: [
        { pointer: '/lines/2/credit', code: 'core.field.invalid', detail: 'y' },
        { pointer: '', code: '', detail: '' },
      ],
      errorsTruncated: true,
      requestId: 'r1',
      traceId: 't1',
    })
  })
  it.each([
    ['a proxy page', new Response('<h1>Bad gateway</h1>', { status: 502, statusText: 'Bad Gateway' })],
    [
      'a truncated body',
      new Response('{"code":', { status: 502, headers: { 'Content-Type': 'application/problem+json' } }),
    ],
    ['a body that is no object', problem(502, {}).clone()],
  ])('survives %s', async (_, answer) => {
    const error = await failing(answer)
    expect(error.code).toBe('http.502')
    expect(isErrorCode(error.code)).toBe(false)
    expect([error.params, error.errors, error.retryable]).toEqual([{}, [], false])
  })
  it('reads Retry-After as a date too', async () => {
    const at = new Date(Date.now() + 5000).toUTCString()
    const error = await failing(problem(503, {}, { 'Retry-After': at }))
    expect(error.retryAfter).toBeGreaterThan(3)
    expect(error.retryAfter).toBeLessThanOrEqual(5)
    expect((await failing(problem(503, {}, { 'Retry-After': 'soon' }))).retryAfter).toBeUndefined()
  })
})

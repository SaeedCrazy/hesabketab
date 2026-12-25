import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createHkClient, isTimeout, RESPONSE_LIMIT_S, withTimeout, type HkFetch } from '../src/index.ts'

beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

/** سروری که هرگز پاسخ نمی‌دهد؛ مثل fetch واقعی با بسته شدن درخواست خطا می‌دهد */
const silent: HkFetch = (request) =>
  new Promise((_resolve, reject) => {
    const stop = (): void => reject(request.signal.reason as Error)
    if (request.signal.aborted) stop()
    else request.signal.addEventListener('abort', stop)
  })
const settled = (answer: Promise<unknown>) =>
  answer.then(
    () => 'answered',
    (error: unknown) => (isTimeout(error) ? 'timeout' : (error as Error).name),
  )

describe('withTimeout', () => {
  it('gives up on a request that is never answered, and closes it', async () => {
    let seen: AbortSignal | undefined
    const answer = settled(
      withTimeout((request) => {
        seen = request.signal
        return silent(request)
      })(new Request('https://a.test/api')),
    )
    await vi.advanceTimersByTimeAsync(RESPONSE_LIMIT_S * 1000 - 1)
    expect(seen?.aborted).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(await answer).toBe('timeout')
    expect(seen?.aborted).toBe(true)
  })

  it('also gives up when the JSON of the answer stops halfway', async () => {
    const half: HkFetch = (request) => {
      const body = new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode('{"a":'))
          request.signal.addEventListener('abort', () => controller.error(request.signal.reason))
        },
      })
      return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'application/json' } }))
    }
    const answer = settled(withTimeout(half, 5)(new Request('https://a.test/api')))
    await vi.advanceTimersByTimeAsync(5000)
    expect(await answer).toBe('timeout')
  })

  it('leaves the answer readable and the time of a file download open', async () => {
    const json = await withTimeout(() => Promise.resolve(Response.json({ a: 1 })), 5)(new Request('https://a.test/api'))
    expect(await json.json()).toEqual({ a: 1 })
    let finish: () => void = () => undefined
    const file = await withTimeout(() => {
      const body = new ReadableStream({
        start(controller) {
          finish = () => controller.close()
        },
      })
      return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'application/zip' } }))
    }, 5)(new Request('https://a.test/api'))
    await vi.advanceTimersByTimeAsync(60_000)
    finish()
    expect((await file.arrayBuffer()).byteLength).toBe(0)
  })

  it('still ends at once when the caller cancels', async () => {
    const caller = new AbortController()
    const answer = settled(withTimeout(silent)(new Request('https://a.test/api', { signal: caller.signal })))
    caller.abort()
    expect(await answer).toBe('AbortError')
    expect(await settled(withTimeout(silent)(new Request('https://a.test/api', { signal: caller.signal })))).toBe(
      'AbortError',
    )
  })

  it('INV-IDEM-01 is not repeated behind the back of a person who already waited all that time', async () => {
    let sent = 0
    const client = createHkClient({
      client: { app: 'web', version: '1' },
      baseUrl: 'https://a.test',
      fetch: withTimeout((request) => {
        sent += 1
        return silent(request)
      }, 5),
    })
    const answer = settled(client.GET('/api/v1/me'))
    await vi.advanceTimersByTimeAsync(60_000)
    expect(await answer).toBe('timeout')
    expect(sent).toBe(1)
  })
})

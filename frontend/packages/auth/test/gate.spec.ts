import type { HkFetch } from '@hk/api-client'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApi, createAuthGate, withAuthGate } from '../src/index.ts'

const problem = (status: number, code: string) =>
  new Response(JSON.stringify({ status, code, title: code }), {
    status,
    headers: { 'Content-Type': 'application/problem+json' },
  })
const EXPIRED = () => problem(401, 'core.auth.unauthenticated')
const STEP_UP = () => problem(401, 'core.auth.mfa_step_up_required')
const seen = async (request: Request) => ({
  key: request.headers.get('Idempotency-Key'),
  csrf: request.headers.get('X-HK-CSRF'),
  body: await request.text(),
})

function script(...answers: (() => Response)[]) {
  const requests: Awaited<ReturnType<typeof seen>>[] = []
  const send: HkFetch = async (request) => {
    requests.push(await seen(request))
    return (answers.shift() ?? (() => Response.json({ ok: true })))()
  }
  return { send, requests }
}

const write = (path = '/api/v1/core/roles') =>
  new Request(`https://a.test${path}`, {
    method: 'POST',
    body: '{"name":"x"}',
    headers: { 'Idempotency-Key': 'one-and-the-same-request', 'X-HK-CSRF': 'old' },
  })

function armed() {
  const gate = createAuthGate()
  gate.armed.value = true
  return gate
}

afterEach(() => vi.restoreAllMocks())

describe('auth gate', () => {
  it('INV-IDEM-01 sends the same request with the same key again after a fresh second factor', async () => {
    const gate = armed()
    const { send, requests } = script(STEP_UP)
    const answer = withAuthGate(send, gate, () => 'new')(write())
    await vi.waitFor(() => expect(gate.challenge.value).toBe('step-up'))
    expect(requests).toHaveLength(1)
    gate.settle(true)
    expect((await answer).status).toBe(200)
    expect(gate.challenge.value).toBeNull()
    expect(requests).toEqual([
      { key: 'one-and-the-same-request', csrf: 'old', body: '{"name":"x"}' },
      { key: 'one-and-the-same-request', csrf: 'new', body: '{"name":"x"}' },
    ])
  })

  it('returns the original answer when the person gives up', async () => {
    const gate = armed()
    const { send, requests } = script(EXPIRED)
    const answer = withAuthGate(send, gate, () => undefined)(write())
    await vi.waitFor(() => expect(gate.challenge.value).toBe('sign-in'))
    gate.settle(false)
    expect((await answer).status).toBe(401)
    expect(requests).toHaveLength(1)
  })

  it('opens one window for many requests', async () => {
    const gate = armed()
    const { send } = script(EXPIRED, EXPIRED, EXPIRED)
    const gated = withAuthGate(send, gate, () => undefined)
    const all = Promise.all([gated(write()), gated(write()), gated(write())])
    await vi.waitFor(() => expect(gate.challenge.value).toBe('sign-in'))
    gate.settle(true)
    expect((await all).map((response) => response.status)).toEqual([200, 200, 200])
  })

  it('waits for the open window before it asks for another thing', async () => {
    const gate = armed()
    const first = gate.ask('step-up')
    const second = gate.ask('sign-in')
    expect(gate.challenge.value).toBe('step-up')
    gate.settle(false)
    expect(await first).toBe(false)
    await vi.waitFor(() => expect(gate.challenge.value).toBe('sign-in'))
    gate.settle(true)
    expect(await second).toBe(true)
  })

  it('tells an unfinished login apart from other refusals', async () => {
    const gate = armed()
    const { send } = script(
      () => problem(403, 'core.auth.mfa_required'),
      () => problem(403, 'core.auth.forbidden'),
    )
    const gated = withAuthGate(send, gate, () => undefined)
    const pending = gated(write())
    await vi.waitFor(() => expect(gate.challenge.value).toBe('second-factor'))
    gate.settle(false)
    expect((await pending).status).toBe(403)
    expect((await gated(write())).status).toBe(403)
    expect(gate.challenge.value).toBeNull()
  })

  it('repeats a write once when another tab renewed the CSRF cookie, and not otherwise', async () => {
    const refused = () => problem(403, 'core.auth.csrf_failed')
    const renewed = script(refused)
    expect((await withAuthGate(renewed.send, armed(), () => 'new')(write())).status).toBe(200)
    expect(renewed.requests.map((request) => request.csrf)).toEqual(['old', 'new'])
    const same = script(refused, refused)
    expect((await withAuthGate(same.send, armed(), () => 'old')(write())).status).toBe(403)
    expect(same.requests).toHaveLength(1)
  })

  it('never asks forever', async () => {
    const gate = armed()
    const { send, requests } = script(STEP_UP, STEP_UP, STEP_UP, STEP_UP)
    const answer = withAuthGate(send, gate, () => undefined)(write())
    for (let round = 0; round < 2; round += 1) {
      await vi.waitFor(() => expect(gate.challenge.value).toBe('step-up'))
      gate.settle(true)
    }
    expect((await answer).status).toBe(401)
    expect(requests).toHaveLength(3)
  })

  it('stays out of the way of the login routes and of a browser that is not signed in', async () => {
    const login = script(EXPIRED)
    const gate = armed()
    expect((await withAuthGate(login.send, gate, () => undefined)(write('/api/v1/auth/login'))).status).toBe(401)
    const nobody = script(EXPIRED)
    expect((await withAuthGate(nobody.send, createAuthGate(), () => undefined)(write())).status).toBe(401)
    expect(gate.challenge.value).toBeNull()
  })

  it('INV-SEC-05 puts the CSRF header on every write of the client and on no read', async () => {
    document.cookie = '__Host-hk_csrf=abc; Secure; Path=/'
    const { send, requests } = script()
    const api = createApi({
      client: { app: 'web', version: '1' },
      gate: createAuthGate(),
      locale: () => 'fa-IR',
      baseUrl: 'https://a.test',
      fetch: send,
    })
    await api.GET('/api/v1/me')
    await api.POST('/api/v1/auth/logout')
    expect(requests[0]?.csrf).toBeNull()
    expect(requests[1]?.csrf).toBe('abc')
  })

  it('gives up on a silent server, but never while the person is signing in again', async () => {
    vi.useFakeTimers()
    try {
      const gate = armed()
      const answers = [EXPIRED, undefined]
      const api = createApi({
        client: { app: 'web', version: '1' },
        gate,
        locale: () => 'fa-IR',
        baseUrl: 'https://a.test',
        fetch: async (request) => {
          const answer = answers.shift()
          if (answer !== undefined) return answer()
          return new Promise((_resolve, reject) =>
            request.signal.addEventListener('abort', () => reject(request.signal.reason as Error)),
          )
        },
      })
      const outcome = api.POST('/api/v1/auth/switch-tenant', { body: { tenant_id: '' as never } }).then(
        () => 'answered',
        (error: unknown) => (error as Error).name,
      )
      await vi.advanceTimersByTimeAsync(10 * 60_000)
      expect(gate.challenge.value).toBe('sign-in') // ده دقیقه پنجرهٔ ورود باز بود
      gate.settle(true)
      await vi.advanceTimersByTimeAsync(31_000)
      expect(await outcome).toBe('TimeoutError')
    } finally {
      vi.useRealTimers()
    }
  })
})

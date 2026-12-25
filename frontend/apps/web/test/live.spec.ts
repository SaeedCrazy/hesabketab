import { SESSION_CHANNEL } from '@hk/auth'
import { aMe, FakeServer, problem } from '@hk/test-utils'
import { QueryClient } from '@tanstack/vue-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, effectScope } from 'vue'
import { useLive } from '../src/app/live.ts'
import { followSession } from '../src/app/web.ts'
import { createTestApp } from './support/app.ts'

class FakeStream extends EventTarget {
  static opened: FakeStream[] = []
  readyState = 0
  constructor(readonly url: string) {
    super()
    FakeStream.opened.push(this)
  }
  close(): void {
    this.readyState = 2
  }
  say(type: string, data = ''): void {
    this.dispatchEvent(new MessageEvent(type, { data }))
  }
  /** پاسخ خطای سرور: مرورگر دیگر خودش وصل نمی‌شود */
  refuse(): void {
    this.readyState = 2
    this.dispatchEvent(new Event('error'))
  }
}

function start() {
  const queries = new QueryClient()
  const reads = vi.spyOn(queries, 'invalidateQueries').mockResolvedValue()
  const scope = effectScope()
  const live = scope.run(() =>
    useLive({
      topics: ['notification', 'jobs'],
      queries,
      open: (url) => new FakeStream(url) as unknown as EventSource,
    }),
  )
  const read = (): unknown[] =>
    reads.mock.calls.splice(0).map(([filter]) => {
      const key: unknown = filter !== undefined && 'queryKey' in filter ? filter.queryKey : undefined
      return Array.isArray(key) ? (key[0] as unknown) : 'everything'
    })
  return { scope, live, read }
}
const latest = (): FakeStream => FakeStream.opened.at(-1) ?? new FakeStream('none')
function show(state: DocumentVisibilityState): void {
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(state)
  document.dispatchEvent(new Event('visibilitychange'))
}

beforeEach(() => {
  vi.useFakeTimers()
  FakeStream.opened = []
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('useLive', () => {
  it('reads the changed resource again and everything after resync', () => {
    const { scope, live, read } = start()
    expect(latest().url).toBe('/api/v1/events/stream?topics=notification,jobs')
    latest().say('ready')
    expect(live?.connected.value).toBe(true)
    expect(read()).toEqual(['core.notifications', 'core.jobs']) // آنچه پیش از وصل شدن آمده بود
    latest().say('message', '{"topic":"jobs","key":"k","version":2}')
    expect(read()).toEqual(['core.jobs'])
    latest().say('message', '{"topic":"something-new","key":"k","version":2}')
    expect(read()).toEqual([])
    latest().say('resync')
    expect(read()).toEqual(['everything'])
    scope.stop()
  })

  it('a refused stream is replaced with a question every 30 seconds and is tried again', () => {
    const { scope, live, read } = start()
    latest().refuse()
    expect(live?.connected.value).toBe(false)
    vi.advanceTimersByTime(30_000)
    expect(read()).toEqual(['core.notifications', 'core.jobs'])
    expect(FakeStream.opened).toHaveLength(2)
    latest().say('ready')
    read()
    vi.advanceTimersByTime(120_000)
    expect(read()).toEqual([]) // جریان باز است و دیگر نمی‌پرسد
    // قطع کوتاه: همان جریان را مرورگر دوباره وصل می‌کند
    latest().dispatchEvent(new Event('error'))
    vi.advanceTimersByTime(30_000)
    expect(FakeStream.opened).toHaveLength(2)
    scope.stop()
    expect(latest().readyState).toBe(2)
  })

  it('a hidden tab has no stream and asks nothing; it starts when seen again', () => {
    const { scope, live, read } = start()
    latest().say('ready')
    read()
    show('hidden')
    expect(latest().readyState).toBe(2)
    expect(live?.connected.value).toBe(false)
    vi.advanceTimersByTime(300_000)
    expect(read()).toEqual([])
    show('visible')
    expect(FakeStream.opened).toHaveLength(2)
    scope.stop()
    show('visible')
    expect(FakeStream.opened).toHaveLength(2)
  })
})

describe('followSession: another tab changed the session', () => {
  async function tab(server: FakeServer) {
    const app = await createTestApp({ server })
    const reload = vi.fn()
    const host = createApp({ render: () => null })
    for (const plugin of app.plugins) if (!Array.isArray(plugin)) host.use(plugin)
    const stop = followSession(host, app.gate, reload)
    const other = new BroadcastChannel(SESSION_CHANNEL)
    return {
      ...app,
      reload,
      tell: () => {
        other.postMessage('changed')
      },
      end: () => {
        stop()
        other.close()
      },
    }
  }
  it('INV-SEC-05: signed out there means the login page here, not a dialog over the old data', async () => {
    let signedOut = false
    const server = new FakeServer().on('GET /me', () => (signedOut ? problem(401, 'core.auth.unauthenticated') : aMe()))
    const { gate, reload, tell, end } = await tab(server)
    signedOut = true
    tell()
    await vi.waitFor(() => {
      expect(reload).toHaveBeenCalledTimes(1)
    })
    expect(gate.challenge.value).toBeNull()
    end()
  })
  it('signed in again there closes the waiting dialog here', async () => {
    const { gate, reload, tell, end } = await tab(new FakeServer())
    const waiting = gate.ask('sign-in')
    tell()
    expect(await waiting).toBe(true)
    expect(reload).not.toHaveBeenCalled()
    end()
  })
  it('INV-SEC-05: another person there means a fresh page here', async () => {
    let me = aMe()
    const { gate, reload, tell, end } = await tab(new FakeServer().on('GET /me', () => me))
    void gate.ask('sign-in')
    me = aMe({ id: 'somebody-else' as never })
    tell()
    await vi.waitFor(() => {
      expect(reload).toHaveBeenCalledTimes(1)
    })
    expect(gate.challenge.value).toBe('sign-in')
    end()
  })
})

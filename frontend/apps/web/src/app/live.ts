import type { QueryClient } from '@tanstack/vue-query'
import { onScopeDispose, readonly, ref, type Ref } from 'vue'

type Topic = 'notification' | 'jobs' | 'attachment'

/** موضوع ← کلید داده‌هایی که دوباره خوانده می‌شود. پیام فقط می‌گوید «چیزی عوض شد» و هیچ داده‌ای در آن نیست (INV-EVT-05). */
const READS: Readonly<Record<Topic, readonly string[]>> = {
  notification: ['core.notifications'],
  jobs: ['core.jobs'],
  attachment: ['core.attachments'],
}
const POLL_MS = 30_000

export interface Live {
  /** جریان باز است؛ وگرنه برنامه هر ۳۰ ثانیه خودش می‌پرسد. */
  readonly connected: Readonly<Ref<boolean>>
}

export interface LiveOptions {
  readonly topics: readonly Topic[]
  readonly queries: QueryClient
  readonly open?: (url: string) => EventSource
}

/**
 * خبر زندهٔ سرور. جریانی که سرور نپذیرد (سه زبانهٔ دیگر باز است، یا Valkey نیست و خبر کارگر به این فرایند نمی‌رسد) جای خود را به
 * پرسیدن هر ۳۰ ثانیه می‌دهد و هر بار دوباره امتحان می‌شود. زبانهٔ پنهان نه جریان دارد و نه می‌پرسد.
 */
export function useLive({ topics, queries, open = (url) => new EventSource(url) }: LiveOptions): Live {
  const connected = ref(false)
  let source: EventSource | undefined
  let timer: ReturnType<typeof setInterval> | undefined

  const reread = (keys: readonly string[]): void => {
    for (const key of keys) void queries.invalidateQueries({ queryKey: [key] })
  }
  const everything = (): void => void queries.invalidateQueries()
  const ours = topics.flatMap((topic) => READS[topic])

  function connect(): void {
    source?.close()
    const stream = open(`/api/v1/events/stream?topics=${topics.join(',')}`)
    source = stream
    stream.addEventListener('ready', () => {
      if (!connected.value) reread(ours) // آنچه پیش از وصل شدن آمده است
      connected.value = true
    })
    stream.addEventListener('resync', everything)
    stream.addEventListener('message', (event: MessageEvent<string>) => {
      reread(readsOf(event.data))
    })
    stream.addEventListener('error', () => {
      connected.value = false // قطع کوتاه را خود مرورگر دوباره وصل می‌کند؛ پاسخ خطا جریان را می‌بندد
    })
  }

  function tick(): void {
    if (connected.value) return
    reread(ours)
    if (source === undefined || source.readyState === 2) connect()
  }

  function stop(): void {
    clearInterval(timer)
    source?.close()
    source = undefined
    connected.value = false
  }

  function start(): void {
    stop()
    if (document.visibilityState === 'hidden') return
    connect()
    timer = setInterval(tick, POLL_MS)
  }

  const seen = (): void => {
    if (document.visibilityState === 'hidden') stop()
    else if (source === undefined) start()
  }
  document.addEventListener('visibilitychange', seen)
  start()
  onScopeDispose(() => {
    document.removeEventListener('visibilitychange', seen)
    stop()
  })
  return { connected: readonly(connected) }
}

function readsOf(data: string): readonly string[] {
  const { topic } = JSON.parse(data) as { topic: string }
  return Object.entries(READS).find(([name]) => name === topic)?.[1] ?? []
}

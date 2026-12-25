import { HkProblem, type HkFetch } from '@hk/api-client'
import { inject, readonly, ref, type InjectionKey, type Ref } from 'vue'

/**
 * کاری که کاربر باید پیش از ادامه بکند: دوباره وارد شود، عامل دوم تازه بدهد، یا (کسب‌وکاری که عامل دوم را لازم کرده) ورودش را
 * کامل کند.
 */
export type Challenge = 'sign-in' | 'step-up' | 'second-factor'

export interface AuthGate {
  /** پنجره‌ای که اکنون باید باز باشد */
  readonly challenge: Readonly<Ref<Challenge | null>>
  /** تا نشستی باز نشده است ۴۰۱ یعنی «وارد نشده»، نه «نشست تمام شد». */
  readonly armed: Ref<boolean>
  /** true یعنی کاربر کار را کرد و درخواست می‌تواند دوباره برود. */
  ask(challenge: Challenge): Promise<boolean>
  settle(done: boolean): void
}

export const GATE_KEY: InjectionKey<AuthGate> = Symbol('hk-auth-gate')

export function useAuthGate(): AuthGate {
  const gate = inject(GATE_KEY)
  if (gate === undefined) throw new Error('the auth gate is not provided')
  return gate
}

export function createAuthGate(): AuthGate {
  const challenge = ref<Challenge | null>(null)
  const armed = ref(false)
  let open: { promise: Promise<boolean>; resolve: (done: boolean) => void } | undefined

  function start(): { promise: Promise<boolean>; resolve: (done: boolean) => void } {
    let resolve: (done: boolean) => void = () => undefined
    const promise = new Promise<boolean>((settled) => {
      resolve = settled
    })
    return { promise, resolve }
  }

  return {
    challenge: readonly(challenge),
    armed,
    async ask(asked) {
      while (open !== undefined && challenge.value !== asked) await open.promise // دو پنجره روی هم نمی‌آید
      if (open === undefined) {
        open = start()
        challenge.value = asked
      }
      return open.promise
    },
    settle(done) {
      const waiting = open
      open = undefined
      challenge.value = null
      waiting?.resolve(done)
    },
  }
}

const SIGN_IN = 'core.auth.unauthenticated'
const STEP_UP = 'core.auth.mfa_step_up_required'
const SECOND_FACTOR = 'core.auth.mfa_required'
const CSRF_FAILED = 'core.auth.csrf_failed'
const CSRF_HEADER = 'X-HK-CSRF'
const MAX_ROUNDS = 3
/** مسیرهایی که خود پنجره‌ها صدا می‌زنند؛ اگر پشت دروازه می‌ماندند پنجره منتظر خودش می‌شد */
const OPEN = /\/api\/v1\/auth\/(?:login|logout|logout-all|otp\/\w+|mfa\/verify|password\/reset|session-handoff)$/u

/**
 * درخواستی که نشست یا عامل دوم کم دارد تا پاسخ کاربر صبر می‌کند و سپس **همان** درخواست با همان `Idempotency-Key` دوباره می‌رود؛
 * پس فرم نیمه‌کاره گم نمی‌شود و کار دو بار انجام نمی‌شود.
 */
export function withAuthGate(send: HkFetch, gate: AuthGate, csrfToken: () => string | undefined): HkFetch {
  return async (request) => {
    if (!gate.armed.value || OPEN.test(new URL(request.url).pathname)) return send(request)
    for (let round = 1; ; round += 1) {
      const response = await send(request.clone())
      if (response.ok || round === MAX_ROUNDS || !(await mayRepeat(request, response, gate, csrfToken))) return response
      const token = csrfToken()
      if (token !== undefined && request.headers.has(CSRF_HEADER)) request.headers.set(CSRF_HEADER, token)
    }
  }
}

async function mayRepeat(
  request: Request,
  response: Response,
  gate: AuthGate,
  csrfToken: () => string | undefined,
): Promise<boolean> {
  if (response.status !== 401 && response.status !== 403) return false
  switch ((await HkProblem.from(response.clone())).code) {
    case SIGN_IN:
      return gate.ask('sign-in')
    case STEP_UP:
      return gate.ask('step-up')
    case SECOND_FACTOR:
      return gate.ask('second-factor')
    case CSRF_FAILED: {
      const token = csrfToken() // زبانهٔ دیگری در همین فاصله نشست را تازه کرده است
      return token !== undefined && token !== request.headers.get(CSRF_HEADER)
    }
    default:
      return false
  }
}

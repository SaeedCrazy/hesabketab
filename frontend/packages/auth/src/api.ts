import {
  createHkClient,
  csrfFromCookie,
  withTimeout,
  type HkClient,
  type HkClientInfo,
  type HkFetch,
  type RetryPolicy,
} from '@hk/api-client'
import { inject, type InjectionKey } from 'vue'
import { withAuthGate, type AuthGate } from './gate.ts'

export type HkApi = HkClient

export const API_KEY: InjectionKey<HkApi> = Symbol('hk-api')

export function useApi(): HkApi {
  const api = inject(API_KEY)
  if (api === undefined) throw new Error('the API client is not provided')
  return api
}

export interface ApiOptions {
  readonly client: HkClientInfo
  readonly gate: AuthGate
  readonly locale: () => string
  readonly baseUrl?: string
  readonly fetch?: HkFetch
  readonly retry?: Partial<RetryPolicy>
}

/**
 * کلاینت برنامه با نشست کوکی. هر نوشتن سرآیند CSRF دارد و هر ۴۰۱ و ۴۰۳ ورود از دروازه می‌گذرد. مهلت پاسخ درون دروازه است، پس زمانی
 * که کاربر برای ورود دوباره می‌گذارد از آن کم نمی‌شود.
 */
export function createApi({ gate, fetch, ...options }: ApiOptions): HkApi {
  const send: HkFetch = fetch ?? ((request) => globalThis.fetch(request))
  return createHkClient({ ...options, fetch: withAuthGate(withTimeout(send), gate, csrfFromCookie) })
}

import { HkProblem, type components } from '@hk/api-client'
import { defineStore } from 'pinia'
import { computed, ref, shallowRef } from 'vue'
import { Access } from './access.ts'
import { useApi } from './api.ts'
import { useAuthGate } from './gate.ts'
import { announceSession } from './tabs.ts'

export type Me = components['schemas']['MeOut']
export type SecondFactor = NonNullable<Me['session']>['mfa_methods'][number]

/**
 * `unknown` هنوز نپرسیده‌ایم؛ `anonymous` وارد نشده؛ `second-factor` ورود نیمه‌کاره؛ `outsider` وارد شده ولی عضو این کسب‌وکار
 * نیست؛ `support` جلسهٔ پشتیبانی؛ `ready` عضو با نشست کامل.
 */
export type SessionStatus = 'unknown' | 'anonymous' | 'second-factor' | 'outsider' | 'support' | 'ready'

/** نشست این مرورگر؛ فقط در حافظه. منبع آن همیشه `GET /me` است، نه پاسخ ورود. */
export const useSession = defineStore('session', () => {
  const api = useApi()
  const gate = useAuthGate()

  const status = ref<SessionStatus>('unknown')
  const me = shallowRef<Me | null>(null)
  const access = shallowRef(Access.none)
  let running: Promise<void> | undefined

  const isSignedIn = computed(() => status.value !== 'unknown' && status.value !== 'anonymous')
  const tenant = computed(() => me.value?.tenant ?? null)
  /** کسب‌وکاری که فقط خوانده می‌شود: فرم‌ها خاموش‌اند و سرور هم ۴۲۳ می‌دهد. */
  const readOnly = computed(() => tenant.value !== null && tenant.value.status !== 'active')

  /** وضعیت را از سرور می‌خواند. قطعی شبکه همان خطای خودش را می‌دهد، نه «وارد نشده». */
  function load(): Promise<void> {
    running ??= read().finally(() => {
      running = undefined
    })
    return running
  }

  async function read(): Promise<void> {
    let found: Me
    try {
      found = (await api.GET('/api/v1/me')).data
    } catch (error) {
      if (!(error instanceof HkProblem)) throw error
      if (error.status === 401) return become('anonymous', null)
      if (error.is('core.auth.forbidden')) return become('support', null) // جلسهٔ پشتیبانی که به‌جای کسی نیست
      throw error
    }
    if (found.tenant === null) return become('outsider', found)
    if (found.session === null) return become('support', found, await accessOf(found.tenant.membership_id))
    if (found.session.mfa_pending) return become('second-factor', found)
    become('ready', found, await accessOf(found.tenant.membership_id))
  }

  async function accessOf(id: components['schemas']['TenantState']['membership_id']): Promise<Access> {
    const { data } = await api.GET('/api/v1/core/members/{id}/effective-permissions', { params: { path: { id } } })
    return new Access(data.permissions)
  }

  function become(next: SessionStatus, found: Me | null, granted: Access = Access.none): void {
    const entered = status.value === 'anonymous' && next !== 'anonymous'
    me.value = found
    access.value = granted
    status.value = next
    gate.armed.value = next !== 'anonymous'
    if (entered) announceSession()
  }

  /** پس از ورود دوباره در همان صفحه: آیا همان آدم است؟ دادهٔ آدم پیشین به دیگری نشان داده نمی‌شود. */
  async function resume(): Promise<boolean> {
    const before = me.value?.id
    await read() // نه load: پرسش پیشین شاید خودش پشت همین پنجره مانده باشد
    if (isSignedIn.value) announceSession() // زبانه‌هایی که با همان نشست تمام شده بودند هم باز می‌شوند
    return before === undefined || before === me.value?.id
  }

  /**
   * زبانهٔ دیگری نشست را عوض کرد: آیا هنوز همان آدم است؟ این‌جا «وارد نشده» خود پاسخ است، پس پرسش از دروازه نمی‌گذرد؛ وگرنه کسی که
   * خارج شده است به جای صفحهٔ ورود، پنجرهٔ ورود دوباره را روی داده‌های خودش می‌دید.
   */
  async function isStillMine(): Promise<boolean> {
    const before = me.value?.id
    if (before === undefined) return true
    gate.armed.value = false
    try {
      await read()
    } finally {
      gate.armed.value = isSignedIn.value
    }
    return me.value?.id === before
  }

  function update(next: Me): void {
    me.value = next
  }

  async function signOut(everywhere = false): Promise<void> {
    await (everywhere ? api.POST('/api/v1/auth/logout-all') : api.POST('/api/v1/auth/logout'))
    announceSession()
  }

  return { status, me, access, isSignedIn, tenant, readOnly, load, resume, isStillMine, update, signOut }
})

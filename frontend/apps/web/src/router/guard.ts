import { useCompany, useSession, type SessionStatus } from '@hk/auth'
import type { App } from 'vue'
import type { NavigationGuard, RouteLocationNormalized, RouteLocationRaw } from 'vue-router'
import { shellLayout } from '../layouts/lazy.ts'
import { forgetHandoff, handoffWaits } from '../modules/auth/handoff.ts'

/** جایی که هر وضعیت نیمه‌کاره باید برود، پیش از هر صفحهٔ کسب‌وکار */
const DETOUR: Readonly<Partial<Record<SessionStatus, string>>> = {
  anonymous: 'login',
  'second-factor': 'second-factor',
  outsider: 'businesses',
}

/**
 * هر صفحه پیش از باز شدن: چه کسی است، ورودش کامل است، عضو این کسب‌وکار است و مجوز صفحه را دارد. این فقط راهنمای کاربر است؛
 * نگهبان واقعی سرور است.
 */
export function guard(app: App): NavigationGuard {
  return async (to) => {
    const audience = to.meta.audience
    if (audience === 'anyone') return true

    const session = app.runWithContext(() => useSession())
    const company = app.runWithContext(() => useCompany())
    try {
      const known = session.status === 'unknown' ? session.load() : undefined
      fetchCode(to) // پس از خود پرسش، تا در صف اتصال‌های مرورگر جلوی آن نایستد
      await known
      // پیش از هر دادهٔ دیگری از این نشست: کاربر هنوز نام حساب را ندیده است. کسی که وارد نیست حسابی برای تأیید ندارد.
      if (session.status === 'anonymous') forgetHandoff()
      else if (handoffWaits()) return { name: 'handoff', replace: true }
      if (session.tenant !== null && session.status !== 'second-factor') await company.ready()
    } catch {
      return { name: 'unreachable', query: { next: to.fullPath }, replace: true }
    }

    if (audience === 'guest') return session.isSignedIn ? safeNext(to.query.next) : true
    if (session.status === 'anonymous') return withNext('login', to)
    if (audience === 'signed-in') return true
    const detour = DETOUR[session.status]
    if (detour !== undefined) return withNext(detour, to)
    const needed = to.meta.permission
    if (needed !== undefined && !session.access.can(needed)) return refused(to)
    return true
  }
}

/**
 * کد صفحه و پوسته هم‌زمان با نشست و مجوزها می‌آید، نه پس از آن‌ها؛ روی 4G نزدیک یک ثانیه زودتر دیده می‌شود. خطایش این‌جا بی‌صدا
 * است، چون خود مسیریاب همان فایل را دوباره می‌خواهد و نبودنش را نشان می‌دهد.
 */
function fetchCode(to: RouteLocationNormalized): void {
  const pages = to.matched.flatMap(({ components }) => Object.values(components ?? {}))
  const lazy = pages.filter((page): page is () => Promise<unknown> => typeof page === 'function')
  if (to.meta.layout !== 'blank') lazy.push(shellLayout)
  for (const load of lazy) load().catch(() => undefined)
}

function withNext(name: string, to: RouteLocationNormalized): RouteLocationRaw {
  return { name, query: to.fullPath === '/' ? {} : { next: to.fullPath } }
}

function refused(to: RouteLocationNormalized): RouteLocationRaw {
  return { name: 'forbidden', params: { pathMatch: to.path.slice(1).split('/') }, query: to.query, replace: true }
}

/** فقط مسیری درون همین برنامه؛ پیوندی که پس از ورود به جای دیگری ببرد پذیرفته نمی‌شود (open redirect). */
export function safeNext(value: unknown): string {
  if (typeof value !== 'string' || !/^\/(?![/\\])/u.test(value)) return '/'
  let url: URL
  try {
    url = new URL(value, location.origin)
  } catch {
    return '/'
  }
  // `/.//host` پس از ساده شدن `//host` می‌شود و مرورگر آن را نشانی سایت دیگری می‌خواند
  if (url.origin !== location.origin || url.pathname.startsWith('//')) return '/'
  return `${url.pathname}${url.search}${url.hash}`
}

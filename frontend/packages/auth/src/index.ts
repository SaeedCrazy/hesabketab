/**
 * نشست، مجوز و شرکت جاری (برنامهٔ فاز ۱ S13؛ ADR 0019). نشست در کوکی `__Host-` است و این بسته هیچ توکن یا دادهٔ شخصی را در
 * storage یا نشانی نمی‌گذارد. مجوزها فقط برای پنهان کردن دکمه‌ها هستند؛ سرور هر درخواست را خودش می‌سنجد.
 */
export { Access, type AccessScope, type Limits } from './access.ts'
export { API_KEY, createApi, useApi, type HkApi } from './api.ts'
export { GATE_KEY, createAuthGate, useAuthGate, withAuthGate, type AuthGate, type Challenge } from './gate.ts'
export { useCan } from './can.ts'
export { useCompany, type Branch, type Company } from './company.ts'
export { useSession, type Me, type SecondFactor, type SessionStatus } from './session.ts'
export { SESSION_CHANNEL, watchOtherTabs, type TabWatcher } from './tabs.ts'

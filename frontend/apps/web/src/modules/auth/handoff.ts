/**
 * نشستی که از کسب‌وکار دیگری آمده و کاربر هنوز نامش را تأیید نکرده است. مرورگری که کسی در آن وارد نبوده نمی‌داند پیوند از کیست؛ پس تا
 * کلیک کاربر، هیچ زبانه‌ای صفحهٔ دیگری نشان نمی‌دهد. فقط یک نشانه است و نام یا توکنی در آن نیست.
 */
const KEY = 'hk.handoff.unconfirmed'
/** بیش از عمر خود توکن (۶۰ ثانیه)؛ تا این مدت شاید زبانهٔ دیگری همین حالا در حال گرفتن نشست باشد */
const CLAIM_MS = 2 * 60_000

export function handoffWaits(): boolean {
  try {
    return localStorage.getItem(KEY) !== null
  } catch {
    return false
  }
}

export function holdHandoff(): void {
  try {
    localStorage.setItem(KEY, String(Date.now()))
  } catch {
    // مرورگری که حافظه نمی‌دهد: خود صفحه تا کلیک کاربر جلو نمی‌رود
  }
}

export function releaseHandoff(): void {
  try {
    localStorage.removeItem(KEY)
  } catch {
    // چیزی نوشته نشده بود
  }
}

/** کسی وارد نیست، پس حسابی برای تأیید هم نیست: نشانه‌ای که از نشست تمام‌شده مانده کنار می‌رود. */
export function forgetHandoff(): void {
  try {
    const since = Number(localStorage.getItem(KEY))
    if (!(Date.now() - since < CLAIM_MS)) releaseHandoff()
  } catch {
    // حافظه‌ای نیست
  }
}

/** توکن پس از `#` را برمی‌دارد و همان لحظه از نوار نشانی پاک می‌کند تا در تاریخچه و Referer نماند. */
export function takeFragment(): string {
  const token = location.hash.slice(1)
  if (token !== '') history.replaceState(history.state, '', location.pathname + location.search)
  return token
}

/** نشانی همین برنامه در میزبان یک کسب‌وکار دیگر؛ درگاه غیرمعمول توسعه حفظ می‌شود. */
export function handoffUrl(host: string, token: string): string {
  const url = new URL(`${location.protocol}//${host}/handoff`)
  if (url.hostname !== host) throw new Error('unexpected workspace host')
  url.port = location.port
  url.hash = token
  return url.href
}

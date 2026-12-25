import type { IsoDateTime } from '@hk/api-client'
import { addDays, type IsoDate } from '@hk/jalali'

const DAY_MS = 86_400_000
const OFFSET_MS = 3.5 * 3_600_000

/** لحظهٔ آغاز یک روز به وقت تهران. ایران از ۱۴۰۱ تغییر ساعت ندارد و همیشه ۳:۳۰+ است. */
export function startOfDay(day: IsoDate, after = 0): IsoDateTime {
  return `${addDays(day, after)}T00:00:00+03:30` as IsoDateTime
}

/** روزی که یک لحظه به وقت تهران در آن است */
export function tehranDay(instant: string): IsoDate {
  return new Date(Date.parse(instant) + OFFSET_MS).toISOString().slice(0, 10) as IsoDate
}

/** اگر پایان یک بازه درست نیمه‌شب تهران باشد، آخرین روز کامل آن؛ وگرنه null و ساعتش باید گفته شود */
export function lastDay(end: string): IsoDate | null {
  return (Date.parse(end) + OFFSET_MS) % DAY_MS === 0 ? addDays(tehranDay(end), -1) : null
}

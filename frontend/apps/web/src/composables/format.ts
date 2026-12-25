import { formatJalali } from '@hk/jalali'
import { toLatinDigits, toPersianDigits } from '@hk/text'
import { useI18n } from 'vue-i18n'

/** تاریخ و ساعت تهران با تقویم شمسی؛ نمایش زبان انگلیسی هم شمسی است، فقط با رقم لاتین. */
export function useFormat() {
  const { locale } = useI18n()
  const digits = (value: string | number): string =>
    locale.value === 'en' ? toLatinDigits(String(value)) : toPersianDigits(String(value))

  const TEHRAN = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Tehran',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  })

  function date(iso: string): string {
    return digits(formatJalali(iso))
  }

  function dateTime(instant: string): string {
    const part = Object.fromEntries(TEHRAN.formatToParts(new Date(instant)).map(({ type, value }) => [type, value]))
    const day = formatJalali(`${part['year'] ?? ''}-${part['month'] ?? ''}-${part['day'] ?? ''}`)
    return digits(`${day} ${part['hour'] ?? ''}:${part['minute'] ?? ''}`)
  }

  return { digits, date, dateTime }
}

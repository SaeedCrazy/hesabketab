import { HkProblem } from '@hk/api-client'
import { toast } from '@hk/ui'
import { useI18n } from 'vue-i18n'
import { useFormat } from './format.ts'

export interface ProblemText {
  readonly title: string
  readonly detail: string
}

/** متن فارسی یا انگلیسی یک خطا: از کاتالوگ خود برنامه، وگرنه متن سرور، و برای قطعی شبکه متن خودمان. */
export function useProblemText(): (error: unknown) => ProblemText {
  const i18n = useI18n()
  const { t } = i18n
  const { digits } = useFormat()
  /** عددی که سرور فرستاده با رقم زبان کاربر؛ نام و کد و هر متن دیگر همان می‌ماند که هست */
  const shown = (params: Readonly<Record<string, unknown>>): Record<string, unknown> =>
    Object.fromEntries(
      Object.entries(params).map(([name, value]) => [
        name,
        typeof value === 'number' || (typeof value === 'string' && /^-?\d+(?:\.\d+)?$/u.test(value))
          ? digits(value)
          : value,
      ]),
    )
  return (error) => {
    if (!(error instanceof HkProblem)) {
      return { title: t('common.problem.offline'), detail: t('common.problem.offlineText') }
    }
    // متن کاتالوگ برای برنامه‌نویس کلاینت است؛ این‌جا یعنی فرم پس از پاسخی گم‌شده عوض شده و تلاش نخست ثبت شده بود
    if (error.is('core.idempotency.key_reused')) {
      return { title: t('common.problem.earlier'), detail: t('common.problem.earlierText') }
    }
    const key = `errors.${error.code}`
    if (i18n.te(`${key}.title`)) return { title: t(`${key}.title`), detail: t(`${key}.detail`, shown(error.params)) }
    if (error.code.startsWith('http.'))
      return { title: t('common.problem.server'), detail: t('common.problem.serverText') }
    return { title: error.title, detail: error.detail }
  }
}

/** خطای کاری که فرم ندارد (دکمهٔ یک ردیف) به شکل اعلان */
export function useProblemToast(): (error: unknown) => void {
  const textOf = useProblemText()
  return (error) => {
    if (error instanceof DOMException && error.name === 'AbortError') return
    const { title, detail } = textOf(error)
    toast(`${title}. ${detail}`, 'error')
  }
}

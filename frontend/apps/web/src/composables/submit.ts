import { HkProblem, uuid7 } from '@hk/api-client'
import { useSession } from '@hk/auth'
import { toast } from '@hk/ui'
import { useQueryClient } from '@tanstack/vue-query'
import { onScopeDispose, readonly, ref, shallowRef, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { focusFieldError } from '../app/forms.ts'
import { useProblemText } from './problems.ts'

export interface Submit<Args extends unknown[]> {
  /** true یعنی کار انجام شد */
  readonly submit: (...args: Args) => Promise<boolean>
  readonly pending: Readonly<Ref<boolean>>
  /** بیش از چند ثانیه طول کشیده است */
  readonly slow: Readonly<Ref<boolean>>
  readonly problem: Readonly<Ref<unknown>>
  /** خطای سرور برای یک فیلد، با نشانی JSON Pointer آن در بدنهٔ درخواست */
  readonly errorAt: (pointer: string) => string | null
  /** پیام خطا برداشته می‌شود؛ کار همان کار است */
  readonly clear: () => void
  /** پنجره از نو باز یا بسته شد: کار تازه‌ای آغاز می‌شود و پاسخ کار پیشین دیگر به آن نمی‌رسد */
  readonly reset: () => void
}

const SLOW_MS = 6000

/**
 * فرستادن یک فرم (الگوی همهٔ صفحه‌ها؛ INV-IDEM-01):
 * - کلیک دوباره تا پاسخ نیامده هیچ کاری نمی‌کند؛
 * - کلید تا **انجام شدن** کار همان می‌ماند. سرور پاسخ خطا را ذخیره نمی‌کند، پس همان کلید پس از هر خطایی درست است و لازم نیست
 *   حدس بزنیم کدام خطا یعنی «انجام نشد»: ۴۰۳ یا ۴۲۹ پس از یک پاسخ گم‌شده چیزی از سرنوشت تلاش نخست نمی‌گوید. اگر کار نخست انجام
 *   شده باشد سرور همان پاسخ را می‌دهد؛
 * - فرمی که پس از پاسخ گم‌شده عوض شده همان کلید را می‌برد. اگر تلاش نخست ثبت شده باشد سرور `key_reused` می‌دهد و کاربر می‌بیند
 *   که کار پیشین انجام شده بود؛ با کلید تازه ردیف دوم ساخته می‌شد؛
 * - دکمه‌های یک فهرست با آرگومان‌هایشان شناخته می‌شوند: ردیف دیگر کار دیگری است و کلید خودش را دارد؛
 * - پاسخ دیررس کاری که پنجره‌اش بسته شده، پنجرهٔ بعدی را نمی‌بندد؛ کاربر با یک اعلان از سرنوشت آن باخبر می‌شود؛
 * - نشست تمام‌شده و عامل دوم کار دروازهٔ `@hk/auth` است و فرم از آن خبر ندارد.
 */
export function useSubmit<Args extends unknown[], T>(
  send: (key: string, ...args: Args) => Promise<T>,
  done?: (value: T) => unknown,
): Submit<Args> {
  const session = useSession()
  const queries = useQueryClient()
  const { t } = useI18n()
  const textOf = useProblemText()
  const pending = ref(false)
  const slow = ref(false)
  const problem = shallowRef<unknown>(null)
  let keys = new Map<string, string>()
  let timer: ReturnType<typeof setTimeout> | undefined
  /** با هر `reset` یکی بالا می‌رود؛ پاسخی که شمارهٔ دیگری دارد مال پنجرهٔ بسته است */
  let opening = 0

  function finish(): void {
    clearTimeout(timer)
    slow.value = false
    pending.value = false
  }

  async function submit(...args: Args): Promise<boolean> {
    if (pending.value) return false
    pending.value = true
    problem.value = null
    const mine = opening
    const own = keys
    const job = JSON.stringify(args)
    const key = own.get(job) ?? uuid7()
    own.set(job, key)
    timer = setTimeout(() => (slow.value = true), SLOW_MS)
    let value: T
    try {
      value = await send(key, ...args)
    } catch (error) {
      if (mine !== opening) {
        if (isRefused(error)) toast(t('common.late.failed'), 'info')
        return false
      }
      finish()
      const earlier = error instanceof HkProblem && error.is('core.idempotency.key_reused')
      if (earlier) {
        own.delete(job)
        void queries.invalidateQueries() // آنچه پیش‌تر ثبت شده در فهرست‌ها دیده شود
      }
      problem.value = error
      if (error instanceof HkProblem && error.status === 423) void session.load() // کسب‌وکار همین حالا فقط‌خواندنی شد
      focusFieldError(error)
      return false
    }
    own.delete(job)
    if (mine !== opening) {
      void queries.invalidateQueries()
      toast(t('common.late.done'), 'info')
      return true
    }
    finish()
    await done?.(value)
    return true
  }

  function reset(): void {
    if (pending.value) toast(t('common.late.running'), 'info')
    opening += 1
    keys = new Map()
    finish()
    problem.value = null
  }
  onScopeDispose(reset)

  return {
    submit,
    pending: readonly(pending),
    slow: readonly(slow),
    problem,
    errorAt: (pointer) =>
      pointer === '/code' && isTaken(problem.value) ? textOf(problem.value).detail : fieldError(problem.value, pointer),
    clear: () => (problem.value = null),
    reset,
  }
}

/** سرور پاسخ داده که کار را نمی‌کند؛ قطعی شبکه، ۵xx و «هنوز در جریان است» چیزی نمی‌گویند. */
function isRefused(error: unknown): boolean {
  return error instanceof HkProblem && error.status < 500 && !error.is('core.idempotency.in_progress')
}

/** کد تکراری را سرور با کد خطای خودش می‌گوید، نه با نشانی فیلد */
const isTaken = (error: unknown): boolean =>
  error instanceof HkProblem && /\.(?:code_taken|duplicate_code)$/u.test(error.code)

function fieldError(error: unknown, pointer: string): string | null {
  if (!(error instanceof HkProblem)) return null
  const item = error.errors.find((found) => found.pointer === pointer || found.pointer.startsWith(`${pointer}/`))
  return item?.detail ?? null
}

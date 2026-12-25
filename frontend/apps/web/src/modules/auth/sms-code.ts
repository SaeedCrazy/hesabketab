import type { components } from '@hk/api-client'
import { useApi } from '@hk/auth'
import { computed, onScopeDispose, ref, type ComputedRef, type Ref } from 'vue'
import { useSubmit, type Submit } from '../../composables/submit.ts'

type OtpRequest = components['schemas']['OtpRequest']

const RESEND_S = 60

export interface SmsCode {
  readonly request: Submit<[OtpRequest]>
  /** پیام فرستاده شده است و کد خواسته می‌شود */
  readonly sent: ComputedRef<boolean>
  readonly challenge: Readonly<Ref<string | null>>
  /** ثانیه‌های مانده تا «ارسال دوباره» */
  readonly wait: Readonly<Ref<number>>
  readonly reset: () => void
}

/** فرستادن کد پیامکی و شمارش معکوس تا ارسال دوباره. پاسخ سرور برای شمارهٔ ناشناس هم همین است، پس صفحه چیزی لو نمی‌دهد. */
export function useSmsCode(): SmsCode {
  const api = useApi()
  const challenge = ref<string | null>(null)
  const wait = ref(0)
  let timer: ReturnType<typeof setInterval> | undefined
  onScopeDispose(() => clearInterval(timer))

  const request = useSubmit(
    async (_key: string, body: OtpRequest) => (await api.POST('/api/v1/auth/otp/request', { body })).data,
    (sent) => {
      challenge.value = sent.challenge
      wait.value = RESEND_S
      clearInterval(timer)
      timer = setInterval(() => {
        wait.value -= 1
        if (wait.value <= 0) clearInterval(timer)
      }, 1000)
    },
  )
  return {
    request,
    challenge,
    wait,
    sent: computed(() => challenge.value !== null),
    reset: () => {
      challenge.value = null
      request.reset()
    },
  }
}

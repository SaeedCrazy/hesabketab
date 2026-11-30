<script setup lang="ts">
import { HkButton, HkFormField, HkInput } from '@hk/ui'
import { Eye, EyeOff, TriangleAlert } from '@lucide/vue'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useSessionStore } from '../../stores/session.ts'

/**
 * ورود (از LoginPage ONE CAFE: فرم، نمایش رمز، هشدار Caps Lock، پیام خطا) — فقط رابط؛ فاز ۰ backend ندارد.
 * برند ONE، SteamBackground (WebGL) و صدا حذف شدند؛ همهٔ متن‌ها از i18n است.
 */
const { t } = useI18n()
const session = useSessionStore()
const router = useRouter()
const route = useRoute()

const username = ref('')
const password = ref('')
const showPassword = ref(false)
const submitting = ref(false)
const capsLock = ref(false)
const failed = ref(false)
const usernameError = ref<string | null>(null)
const passwordError = ref<string | null>(null)

const nextPath = computed(() =>
  typeof route.query.next === 'string' && route.query.next.startsWith('/') ? route.query.next : '/',
)

function detectCapsLock(event: KeyboardEvent): void {
  capsLock.value = event.getModifierState('CapsLock')
}

async function submit(): Promise<void> {
  usernameError.value = username.value.trim() === '' ? t('common.required') : null
  passwordError.value = password.value === '' ? t('common.required') : null
  if (usernameError.value || passwordError.value) return
  submitting.value = true
  failed.value = false
  try {
    if (await session.signInStub(username.value, password.value)) await router.replace(nextPath.value)
    else failed.value = true
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <main class="grid min-h-screen bg-base lg:grid-cols-[1.1fr_1fr]">
    <div
      class="relative hidden overflow-hidden border-e border-subtle bg-sunken lg:flex lg:flex-col lg:items-center lg:justify-center"
      aria-hidden="true"
    >
      <div class="size-[400px] rounded-full border border-subtle" />
      <p class="absolute text-5xl font-extrabold text-strong">{{ t('common.appName') }}</p>
    </div>

    <div class="flex items-center justify-center px-6 py-16">
      <form class="w-full max-w-sm" novalidate @submit.prevent="submit">
        <h1 class="text-3xl font-extrabold text-strong">{{ t('auth.login.title') }}</h1>
        <p class="mt-2 text-sm text-secondary">{{ t('auth.login.subtitle') }}</p>

        <div class="mt-10 flex flex-col gap-5">
          <HkFormField :label="t('auth.login.username')" :error="usernameError" required>
            <HkInput
              v-model="username"
              size="lg"
              dir="ltr"
              name="username"
              autocomplete="username"
              autocapitalize="off"
              spellcheck="false"
            />
          </HkFormField>
          <HkFormField :label="t('auth.login.password')" :error="passwordError" required>
            <div class="relative">
              <HkInput
                v-model="password"
                size="lg"
                dir="ltr"
                name="password"
                class="pe-12"
                :type="showPassword ? 'text' : 'password'"
                autocomplete="current-password"
                @keydown="detectCapsLock"
                @keyup="detectCapsLock"
              />
              <button
                type="button"
                class="absolute inset-y-0 start-1 my-auto grid size-10 place-items-center rounded-lg text-secondary hover:bg-hover"
                :aria-label="showPassword ? t('ui.password.hide') : t('ui.password.show')"
                :aria-pressed="showPassword"
                @click="showPassword = !showPassword"
              >
                <component :is="showPassword ? EyeOff : Eye" class="size-4" aria-hidden="true" />
              </button>
            </div>
          </HkFormField>
          <p v-if="capsLock" class="flex items-center gap-2 text-xs text-warning" role="status">
            <TriangleAlert class="size-4" aria-hidden="true" />{{ t('auth.login.capsLock') }}
          </p>
          <p v-if="failed" class="rounded-xl bg-danger-soft px-4 py-3 text-sm text-danger" role="alert">
            {{ t('auth.login.failed') }}
          </p>
          <HkButton type="submit" size="lg" class="w-full" :loading="submitting">
            {{ submitting ? t('auth.login.submitting') : t('auth.login.submit') }}
          </HkButton>
          <p class="text-xs text-muted">{{ t('common.phase0Notice') }}</p>
        </div>
      </form>
    </div>
  </main>
</template>

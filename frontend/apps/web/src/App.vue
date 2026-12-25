<script setup lang="ts">
import { useAuthGate, useCompany, useSession } from '@hk/auth'
import { setLocale, type HkI18n } from '@hk/i18n'
import { HkToastHost } from '@hk/ui'
import { computed, onScopeDispose, ref, watch, watchEffect } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useNavigation } from './app/arrival.ts'
import { followForms } from './app/forms.ts'
import StartingPage from './app/StartingPage.vue'
import { patiently, shellLayout } from './layouts/lazy.ts'
import { usePrefsStore } from './stores/prefs.ts'

const props = defineProps<{ i18n: HkI18n }>()

const ShellLayout = patiently(shellLayout)
const AuthDialogs = patiently(() => import('./modules/auth/AuthDialogs.vue'))

const route = useRoute()
const { t } = useI18n()
const session = useSession()
const company = useCompany()
const gate = useAuthGate()
usePrefsStore() // تم برای صفحه‌های پیش از ورود هم

const title = computed(() => (route.meta.titleKey ? t(route.meta.titleKey) : t('common.appName')))
watchEffect(() => {
  document.title = route.meta.titleKey ? `${title.value} | ${t('common.appName')}` : title.value
})
const router = useRouter()
const { opening, slow, announced, arrived } = useNavigation(router, () => title.value)
onScopeDispose(followForms())
// زبان را خود کاربر در حسابش نگه می‌دارد، نه مرورگر
watch(
  () => session.me?.locale,
  (locale) => {
    if (locale !== undefined) void setLocale(props.i18n, locale === 'en-US' ? 'en' : 'fa')
  },
)
/** پنجره‌های ورود دوباره پیش از نیاز آماده‌اند، ولی نه پیش از خود صفحه */
const settled = ref(false)
const settle = () => void setTimeout(() => (settled.value = true), 1_000)
router.isReady().then(settle, settle)

/** صفحهٔ وابسته به شرکت با عوض شدن شرکت از نو ساخته می‌شود؛ فرم نیمه‌کارهٔ یک شرکت در شرکت دیگر باز نمی‌ماند. */
const pageKey = computed(() => [route.path, route.meta.company === true ? company.id : null].join('|'))
</script>

<template>
  <div
    v-if="opening !== null"
    role="progressbar"
    :aria-label="t('shell.navigation.opening')"
    class="fixed inset-x-0 top-0 z-[90] h-1 overflow-hidden bg-brand-soft"
  >
    <div class="h-full w-1/3 bg-brand animate-travel" />
  </div>
  <p
    v-if="opening !== null && slow"
    class="card fixed inset-x-4 top-3 z-[90] mx-auto max-w-sm bg-overlay px-4 py-3 text-center text-sm text-default"
  >
    {{ t('shell.navigation.slow') }}
  </p>
  <!-- تنها ناحیهٔ زندهٔ ناوبری: نام صفحهٔ تازه، یا کندی شبکه -->
  <p class="sr-only" aria-live="polite">{{ opening !== null && slow ? t('shell.navigation.slow') : announced }}</p>
  <StartingPage v-if="route.matched.length === 0" />
  <ShellLayout v-else-if="route.meta.layout !== 'blank'" :opening="opening">
    <RouterView v-slot="{ Component }">
      <component :is="Component" :key="pageKey" @vue:mounted="arrived" />
    </RouterView>
  </ShellLayout>
  <RouterView v-else v-slot="{ Component }">
    <component :is="Component" :key="pageKey" @vue:mounted="arrived" />
  </RouterView>
  <AuthDialogs v-if="(settled && session.isSignedIn) || gate.challenge.value !== null" />
  <HkToastHost />
</template>

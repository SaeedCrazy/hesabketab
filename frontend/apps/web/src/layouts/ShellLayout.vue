<script setup lang="ts">
import { useApi, useCompany, useSession } from '@hk/auth'
import { HkAppShell, HkButton, HkSelect, type HkNavSection } from '@hk/ui'
import { Eye, Headset, LogOut } from '@lucide/vue'
import { useQuery } from '@tanstack/vue-query'
import { computed, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { REFERENCE } from '../app/queries.ts'
import type { NavSection } from '../env.d.ts'
import { useSignOut } from '../modules/auth/sign-out.ts'
import { usePrefsStore } from '../stores/prefs.ts'
import NotificationBell from './NotificationBell.vue'

defineProps<{ opening?: string | null }>()

/** پوستهٔ برنامهٔ مستأجر: منو از route meta و مجوز کاربر (۰۱ §۵-۲۳-۳)، شرکت جاری، زنگ اعلان و پیام‌های ماندگار */
const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const prefs = usePrefsStore()
const session = useSession()
const company = useCompany()
const api = useApi()
const signOut = useSignOut()

const SECTIONS: readonly NavSection[] = ['daily', 'accounting', 'settings']

const sections = computed<HkNavSection[]>(() =>
  SECTIONS.map((key) => ({
    key,
    label: t(`shell.nav.sections.${key}`),
    items: router
      .getRoutes()
      .filter(({ meta }) => meta.nav?.section === key)
      .filter(({ meta }) => meta.permission === undefined || session.access.can(meta.permission))
      .sort((a, b) => (a.meta.nav?.order ?? 0) - (b.meta.nav?.order ?? 0))
      .map(({ path, meta }) => ({ to: path, label: t(meta.nav?.labelKey ?? ''), icon: meta.nav?.icon })),
  })).filter((section) => section.items.length > 0),
)

const title = computed(() => (route.meta.titleKey ? t(route.meta.titleKey) : t('common.appName')))

const companies = computed(() => company.companies.map(({ id, name }) => ({ value: id, label: name })))
const chosen = computed({
  get: () => (company.id ?? '') as string,
  set: (id) => {
    const next = company.companies.find((item) => item.id === id)
    if (next === undefined) return
    company.select(next.id)
    // جزئیات یک سال مالی از آن شرکت پیشین است؛ فهرست همان بخش در شرکت تازه باز می‌شود
    if (route.meta.company === true && Object.keys(route.params).length > 0)
      void router.push(route.path.slice(0, route.path.lastIndexOf('/')))
  },
})

/** کاربر پشتیبانی `/meta/client-config` را می‌خواند ولی اعلان ندارد */
const config = useQuery({
  queryKey: ['meta.client-config'],
  queryFn: async ({ signal }) => (await api.GET('/api/v1/meta/client-config', { signal })).data,
  staleTime: REFERENCE,
  enabled: computed(() => session.tenant !== null),
})
watch(
  () => config.data.value?.amount_display_unit,
  (unit) => {
    if (unit === 'IRR' || unit === 'IRT') prefs.businessUnit = unit
  },
  { immediate: true },
)
</script>

<template>
  <HkAppShell
    :title="title"
    :sections="sections"
    :opening="opening"
    :theme="prefs.theme"
    @toggle-theme="prefs.toggleTheme()"
  >
    <template #brand>
      <RouterLink to="/" class="min-w-0">
        <span class="block text-lg font-extrabold text-strong">{{ t('common.appName') }}</span>
        <span v-if="session.tenant" class="block truncate text-xs text-secondary" dir="auto">
          {{ session.tenant.display_name }}
        </span>
      </RouterLink>
    </template>
    <template v-if="companies.length > 1" #context>
      <label class="flex flex-col gap-1.5 text-xs text-muted">
        {{ t('shell.company.label') }}
        <HkSelect v-model="chosen" :options="companies" data-testid="company-switcher" />
      </label>
    </template>
    <template #title>
      <h1 class="line-clamp-2 break-words text-lg leading-7 font-bold text-strong">{{ title }}</h1>
      <p v-if="company.current" class="truncate text-xs text-secondary" dir="auto" data-testid="current-company">
        {{ company.current.name }}
      </p>
    </template>
    <template #actions>
      <NotificationBell v-if="session.status === 'ready' && session.access.can('core.notification.self')" />
    </template>
    <template #user>
      <div class="flex items-center gap-3">
        <RouterLink to="/profile" class="flex min-w-0 flex-1 items-center gap-3 rounded-xl">
          <span
            class="grid size-10 shrink-0 place-items-center rounded-full bg-brand-soft font-bold text-brand"
            aria-hidden="true"
          >
            {{ session.me?.display_name.charAt(0) }}
          </span>
          <span class="min-w-0">
            <span class="block truncate text-sm font-medium text-default" dir="auto">{{
              session.me?.display_name
            }}</span>
            <span class="block text-xs text-muted">{{ t('shell.user.profile') }}</span>
          </span>
        </RouterLink>
        <HkButton variant="ghost" icon-only :label="t('shell.user.logout')" @click="signOut()">
          <LogOut class="size-4 rtl:-scale-x-100" aria-hidden="true" />
        </HkButton>
      </div>
    </template>
    <template #banner>
      <div
        v-if="session.status === 'support'"
        role="status"
        class="flex items-start gap-3 bg-brand-soft px-4 py-3 text-sm leading-6 text-brand sm:px-8"
      >
        <Headset class="mt-1 size-4 shrink-0" aria-hidden="true" />
        <p>
          <strong>{{ t('shell.support.title') }}</strong> {{ t('shell.support.text') }}
        </p>
      </div>
      <div
        v-if="session.readOnly"
        role="status"
        data-testid="read-only"
        class="flex items-start gap-3 bg-warning-soft px-4 py-3 text-sm leading-6 text-warning sm:px-8"
      >
        <Eye class="mt-1 size-4 shrink-0" aria-hidden="true" />
        <p>
          <strong>{{ t('shell.readOnly.title') }}</strong> {{ t('shell.readOnly.text') }}
        </p>
      </div>
    </template>
    <slot />
  </HkAppShell>
</template>

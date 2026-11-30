<script setup lang="ts">
import { HkAppShell, HkButton, type HkNavSection } from '@hk/ui'
import { BookOpenText, ChartNoAxesCombined, LogOut } from '@lucide/vue'
import { computed, type Component } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { usePrefsStore } from '../stores/prefs.ts'
import { useSessionStore } from '../stores/session.ts'

/** پوستهٔ برنامهٔ مستأجر: منو از route meta (۰۱ §۵-۲۳-۳)، انتخابگر شرکت و سال مالی (نمایشی در فاز ۰) */
const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const prefs = usePrefsStore()
const session = useSessionStore()

const ICONS: Record<string, Component> = { home: ChartNoAxesCombined, 'ledger-journal': BookOpenText }
const SECTION_ORDER = ['daily', 'accounting'] as const

const sections = computed<HkNavSection[]>(() =>
  SECTION_ORDER.map((key) => ({
    key,
    label: t(`shell.nav.sections.${key}`),
    items: router
      .getRoutes()
      .filter((r) => r.meta.nav?.section === key)
      .sort((a, b) => (a.meta.nav?.order ?? 0) - (b.meta.nav?.order ?? 0))
      .map((r) => ({ to: r.path, label: t(r.meta.nav?.labelKey ?? ''), icon: ICONS[String(r.name)] })),
  })).filter((s) => s.items.length > 0),
)

const title = computed(() => (route.meta.titleKey ? t(route.meta.titleKey) : t('common.appName')))

async function signOut(): Promise<void> {
  session.signOut()
  await router.replace({ name: 'login' })
}
</script>

<template>
  <HkAppShell :title="title" :sections="sections" :theme="prefs.theme" @toggle-theme="prefs.toggleTheme()">
    <template #brand>
      <RouterLink to="/" class="text-lg font-extrabold text-strong">{{ t('common.appName') }}</RouterLink>
    </template>
    <template #user>
      <div class="flex items-center gap-3">
        <div class="grid size-10 place-items-center rounded-full bg-brand-soft font-bold text-brand" aria-hidden="true">
          {{ session.user?.username.charAt(0).toUpperCase() }}
        </div>
        <div class="min-w-0 flex-1">
          <p class="truncate text-sm font-medium text-default" dir="auto">{{ session.user?.username }}</p>
          <p class="truncate text-xs text-muted">
            {{ t('shell.company') }} · {{ t('shell.fiscalYear', { year: '۱۴۰۵' }) }}
          </p>
        </div>
        <HkButton variant="ghost" icon-only :label="t('shell.user.logout')" @click="signOut">
          <LogOut class="size-4" aria-hidden="true" />
        </HkButton>
      </div>
    </template>
    <slot />
  </HkAppShell>
</template>

<script setup lang="ts">
import { Menu, Moon, Sun, X } from '@lucide/vue'
import { computed, nextTick, ref, watch, type Component } from 'vue'
import { useI18n } from 'vue-i18n'
import { RouterLink, useRoute } from 'vue-router'

/**
 * پوستهٔ برنامه (AppShell از ONE CAFE): سایدبار ثابت در سمت آغاز (راست در RTL)، هدر چسبان، بخش‌بندی منو، کشوی
 * موبایل. منو از route meta و مجوز ساخته می‌شود (برنامه آن را می‌دهد). ساعت باز و بسته، صدا، WebGL و برند ONE
 * حذف شدند؛ `aria-current` حفظ شد؛ پیوند پرش به محتوا افزوده شد؛ اسلات `assistant` فقط وقتی دستیار روشن است.
 */
export interface HkNavItem {
  to: string
  label: string
  icon?: Component
}
export interface HkNavSection {
  key: string
  label: string
  items: readonly HkNavItem[]
}

const props = withDefaults(
  defineProps<{ title: string; sections: readonly HkNavSection[]; theme?: string; assistantEnabled?: boolean }>(),
  { theme: 'dark', assistantEnabled: false },
)
const emit = defineEmits<{ toggleTheme: [] }>()

const { t } = useI18n()
const route = useRoute()
const menuOpen = ref(false)
const menuButton = ref<HTMLButtonElement | null>(null)
const closeButton = ref<HTMLButtonElement | null>(null)

const isActive = (to: string) => (to === '/' ? route.path === '/' : route.path.startsWith(to))
const isLight = computed(() => props.theme === 'light')

watch(
  () => route.fullPath,
  () => {
    menuOpen.value = false
  },
)
async function openMenu(): Promise<void> {
  menuOpen.value = true
  await nextTick()
  closeButton.value?.focus()
}
function closeMenu(): void {
  menuOpen.value = false
  void nextTick(() => menuButton.value?.focus())
}
</script>

<template>
  <div class="min-h-screen bg-base">
    <a
      href="#hk-main"
      class="sr-only-focusable fixed top-2 start-2 z-[60] rounded-lg bg-brand px-4 py-2 text-on-brand"
      >{{ t('ui.shell.skipToContent') }}</a
    >

    <aside
      class="fixed inset-y-0 start-0 z-40 w-68 flex-col border-e border-subtle bg-sunken lg:flex"
      :class="menuOpen ? 'flex' : 'hidden'"
      @keydown.esc="closeMenu"
    >
      <div class="flex items-center justify-between px-6 pt-7 pb-6">
        <slot name="brand" />
        <button
          ref="closeButton"
          type="button"
          class="grid size-9 place-items-center rounded-lg text-secondary hover:bg-hover lg:hidden"
          :aria-label="t('ui.shell.closeMenu')"
          @click="closeMenu"
        >
          <X class="size-5" aria-hidden="true" />
        </button>
      </div>
      <nav :aria-label="t('ui.shell.mainNav')" class="flex-1 overflow-y-auto px-3">
        <template v-for="section in sections" :key="section.key">
          <p class="px-4 pt-4 pb-1.5 text-xs font-medium text-muted">{{ section.label }}</p>
          <ul class="flex flex-col gap-1">
            <li v-for="item in section.items" :key="item.to">
              <RouterLink
                :to="item.to"
                :aria-current="isActive(item.to) ? 'page' : undefined"
                class="flex items-center gap-3 rounded-xl border-s-[3px] px-4 py-3 text-[15px]"
                :class="
                  isActive(item.to)
                    ? 'border-brand bg-hover text-strong'
                    : 'border-transparent text-secondary hover:bg-hover hover:text-default'
                "
              >
                <component
                  :is="item.icon"
                  v-if="item.icon"
                  class="size-[18px]"
                  :class="isActive(item.to) ? 'text-brand' : ''"
                  aria-hidden="true"
                />
                {{ item.label }}
              </RouterLink>
            </li>
          </ul>
        </template>
      </nav>
      <div class="m-3 rounded-2xl border border-subtle bg-raised p-4">
        <slot name="user" />
      </div>
    </aside>
    <div v-if="menuOpen" class="fixed inset-0 z-30 bg-scrim lg:hidden" aria-hidden="true" @click="closeMenu" />

    <div class="lg:ps-68">
      <header class="sticky top-0 z-20 flex h-18 items-center gap-3 border-b border-subtle bg-base px-4 sm:px-8">
        <button
          ref="menuButton"
          type="button"
          class="grid size-10 place-items-center rounded-xl border border-subtle text-secondary lg:hidden"
          :aria-label="t('ui.shell.openMenu')"
          :aria-expanded="menuOpen"
          @click="openMenu"
        >
          <Menu class="size-5" aria-hidden="true" />
        </button>
        <div class="min-w-0 flex-1">
          <slot name="title">
            <h1 class="truncate text-lg font-bold text-strong">{{ title }}</h1>
          </slot>
        </div>
        <slot name="actions" />
        <div v-if="assistantEnabled && $slots.assistant"><slot name="assistant" /></div>
        <button
          type="button"
          class="grid size-10 place-items-center rounded-xl border border-subtle text-secondary hover:bg-hover"
          :aria-label="t('ui.shell.themeToggle')"
          :aria-pressed="isLight"
          data-testid="theme-toggle"
          @click="emit('toggleTheme')"
        >
          <component :is="isLight ? Moon : Sun" class="size-4" aria-hidden="true" />
        </button>
      </header>
      <main id="hk-main" tabindex="-1" class="px-4 pt-6 pb-28 sm:px-8 sm:pt-8">
        <slot />
      </main>
    </div>
  </div>
</template>

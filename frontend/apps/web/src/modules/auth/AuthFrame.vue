<script setup lang="ts">
import { useI18n } from 'vue-i18n'

/** قاب صفحه‌های پیش از برنامه: یک ستون باریک و خوانا، و روی نمایشگر پهن یک کنارهٔ آرام با نام برنامه. */
defineProps<{ title: string; text?: string }>()
const { t } = useI18n()
</script>

<template>
  <div class="grid min-h-screen bg-base lg:grid-cols-[1.1fr_1fr]">
    <div
      class="relative hidden overflow-hidden border-e border-subtle bg-sunken lg:flex lg:flex-col lg:items-center lg:justify-center"
      aria-hidden="true"
    >
      <div class="size-[400px] rounded-full border border-subtle" />
      <p class="absolute text-5xl font-extrabold text-strong">{{ t('common.appName') }}</p>
    </div>
    <main class="flex min-w-0 items-center justify-center px-6 py-12">
      <div class="flex w-full max-w-sm flex-col gap-8">
        <header class="flex flex-col gap-2">
          <p class="text-sm font-bold text-brand lg:hidden">{{ t('common.appName') }}</p>
          <h1 class="text-2xl font-extrabold text-strong">{{ title }}</h1>
          <p v-if="text" class="text-sm leading-7 text-secondary">{{ text }}</p>
        </header>
        <slot />
      </div>
    </main>
  </div>
</template>

<script setup lang="ts">
import { CircleAlert, CircleCheck, Info, TriangleAlert } from '@lucide/vue'

/** پیام درون صفحه. خطا `role="alert"` دارد تا صفحه‌خوان همان لحظه بخواند؛ بقیه مؤدبانه‌اند. */
withDefaults(defineProps<{ tone?: 'info' | 'success' | 'warning' | 'danger'; title?: string; live?: boolean }>(), {
  tone: 'info',
  live: true,
})

const ICONS = { info: Info, success: CircleCheck, warning: TriangleAlert, danger: CircleAlert } as const
const TONES = {
  info: 'bg-neutral-soft text-default',
  success: 'bg-success-soft text-success',
  warning: 'bg-warning-soft text-warning',
  danger: 'bg-danger-soft text-danger',
} as const
</script>

<template>
  <div
    :role="live ? (tone === 'danger' ? 'alert' : 'status') : undefined"
    class="flex items-start gap-3 rounded-xl px-4 py-3 text-sm leading-6"
    :class="TONES[tone]"
  >
    <component :is="ICONS[tone]" class="mt-1 size-4 shrink-0" aria-hidden="true" />
    <div class="min-w-0 flex-1">
      <p v-if="title" class="font-bold">{{ title }}</p>
      <slot />
    </div>
  </div>
</template>

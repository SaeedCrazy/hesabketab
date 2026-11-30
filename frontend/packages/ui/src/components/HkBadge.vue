<script setup lang="ts">
/** نشان وضعیت؛ هر جفت متن و پس‌زمینهٔ آن در هر سه تم ≥ ۴٫۵:۱ است (test/contrast.spec.ts) */
withDefaults(defineProps<{ tone?: 'neutral' | 'success' | 'danger' | 'warning' | 'brand' }>(), { tone: 'neutral' })

const TONES = {
  neutral: 'bg-neutral-soft text-default',
  success: 'bg-success-soft text-success',
  danger: 'bg-danger-soft text-danger',
  warning: 'bg-warning-soft text-warning',
  brand: 'bg-brand-soft text-brand',
} as const
</script>

<template>
  <span class="inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-medium" :class="TONES[tone]">
    <slot />
  </span>
</template>

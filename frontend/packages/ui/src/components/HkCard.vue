<script setup lang="ts">
/** کارت و پنل (Panel از ONE CAFE): عنوان، زیرعنوان، اسلات کنش‌ها و پانویس؛ سطح عنوان قابل‌تنظیم برای ساختار صفحه */
withDefaults(
  defineProps<{
    title?: string
    subtitle?: string
    headingLevel?: 2 | 3 | 4
    padded?: boolean
    as?: 'section' | 'div'
  }>(),
  { headingLevel: 2, padded: true, as: 'section' },
)
</script>

<template>
  <component :is="as" class="card flex flex-col">
    <header v-if="title || $slots.actions" class="flex items-center gap-3 px-5 pt-5 sm:px-6 sm:pt-6">
      <div class="min-w-0 flex-1">
        <component :is="`h${headingLevel}`" v-if="title" class="text-base font-bold text-strong">{{ title }}</component>
        <p v-if="subtitle" class="mt-1 text-xs text-muted">{{ subtitle }}</p>
      </div>
      <slot name="actions" />
    </header>
    <div class="flex-1" :class="padded ? 'p-5 sm:p-6' : ''">
      <slot />
    </div>
    <footer v-if="$slots.footer" class="border-t border-subtle px-5 py-4 sm:px-6">
      <slot name="footer" />
    </footer>
  </component>
</template>

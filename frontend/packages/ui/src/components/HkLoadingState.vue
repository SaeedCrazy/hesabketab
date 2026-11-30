<script setup lang="ts">
/** حالت بارگذاری: `role="status"` تا صفحه‌خوان آن را مؤدبانه اعلام کند؛ چرخنده در liteMode می‌ایستد */
withDefaults(defineProps<{ label: string; inline?: boolean }>(), { inline: false })
</script>

<template>
  <div
    role="status"
    class="flex items-center gap-3 text-sm text-secondary"
    :class="inline ? '' : 'justify-center px-6 py-12'"
  >
    <span
      class="hk-spin inline-block size-5 rounded-full border-2 border-field border-t-transparent"
      aria-hidden="true"
    />
    <span>{{ label }}</span>
  </div>
</template>

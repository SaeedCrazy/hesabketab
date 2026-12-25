<script setup lang="ts">
/** توضیح کوتاه صفحه و دکمه‌های آن؛ عنوان صفحه را پوسته از route meta می‌گذارد. */
defineProps<{ text: string }>()
</script>

<template>
  <div class="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
    <p class="max-w-2xl text-sm leading-7 text-secondary">{{ text }}</p>
    <div v-if="$slots.default" class="flex min-w-0 flex-wrap gap-2"><slot /></div>
  </div>
</template>

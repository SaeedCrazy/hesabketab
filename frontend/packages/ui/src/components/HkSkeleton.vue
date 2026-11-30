<script setup lang="ts">
/** جای‌نگهدار تزئینی؛ برای صفحه‌خوان پنهان است و اعلام بارگذاری با HkLoadingState است */
withDefaults(defineProps<{ lines?: number }>(), { lines: 3 })
</script>

<template>
  <div class="flex flex-col gap-2" aria-hidden="true">
    <div v-for="n in lines" :key="n" class="h-4 rounded-md bg-hover" :class="n === lines ? 'w-2/3' : 'w-full'" />
  </div>
</template>

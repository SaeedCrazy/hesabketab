<script setup lang="ts">
import type { Component } from 'vue'

/** حالت خالی (EmptyState از ONE CAFE)؛ آیکون تزئینی است و aria-hidden دارد */
withDefaults(defineProps<{ icon?: Component; title: string; text?: string }>(), {})
</script>

<template>
  <div class="flex flex-col items-center justify-center gap-3 px-6 py-12 text-center">
    <div
      v-if="icon"
      class="grid size-12 place-items-center rounded-2xl border border-subtle bg-sunken text-secondary"
      aria-hidden="true"
    >
      <component :is="icon" class="size-5" />
    </div>
    <p class="font-medium text-default">{{ title }}</p>
    <p v-if="text" class="max-w-xs text-sm leading-6 text-muted">{{ text }}</p>
    <slot />
  </div>
</template>

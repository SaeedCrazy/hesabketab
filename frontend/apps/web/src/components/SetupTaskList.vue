<script setup lang="ts">
import { ArrowLeft } from '@lucide/vue'
import { useTextOr } from '../composables/maybe-text.ts'
import { localLink, type SetupTask } from './setup-tasks.ts'

defineProps<{ tasks: readonly SetupTask[] }>()
const textOr = useTextOr()
</script>

<template>
  <ul class="flex flex-col gap-1">
    <li v-for="task in tasks" :key="task.code + task.link">
      <RouterLink
        v-if="localLink(task.link)"
        :to="task.link"
        class="flex min-h-11 items-center justify-between gap-3 rounded-lg px-2 underline underline-offset-4 hover:bg-hover"
      >
        <span>{{ textOr(task.title_key, task.code) }}</span>
        <ArrowLeft class="size-4 shrink-0 ltr:-scale-x-100" aria-hidden="true" />
      </RouterLink>
      <span v-else class="px-2">{{ textOr(task.title_key, task.code) }}</span>
    </li>
  </ul>
</template>

<script setup lang="ts">
import { useId } from 'vue'

defineOptions({ inheritAttrs: false })

/** بله یا نه با برچسب کنار آن؛ کل ناحیهٔ برچسب کلیک می‌شود (هدف لمسی ≥ ۴۴px با padding) */
const model = defineModel<boolean>({ default: false })
defineProps<{ label: string; hint?: string; disabled?: boolean; labelHidden?: boolean }>()

const id = useId()
</script>

<template>
  <div class="relative flex items-start gap-3 py-2">
    <input
      v-bind="$attrs"
      :id="id"
      v-model="model"
      type="checkbox"
      class="mt-0.5 size-5 shrink-0 accent-brand-solid"
      :disabled="disabled"
      :aria-describedby="hint ? `${id}-hint` : undefined"
    />
    <div class="min-w-0" :class="labelHidden ? 'sr-only' : ''">
      <label :for="id" class="text-sm leading-6" :class="disabled ? 'text-muted' : 'text-default'">{{ label }}</label>
      <p v-if="hint" :id="`${id}-hint`" class="text-xs leading-5 text-muted">{{ hint }}</p>
    </div>
  </div>
</template>

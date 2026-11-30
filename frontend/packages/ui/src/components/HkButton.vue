<script setup lang="ts">
import { computed } from 'vue'

/**
 * دکمه (btn-primary، btn-ghost، btn-danger از ONE CAFE). دکمهٔ فقط‌آیکونی باید `label` (از i18n) داشته باشد و
 * همان aria-label می‌شود (۰۱ §۵-۲۳-۱۰). `size="lg"` هدف لمسی ≥ ۴۴px صندوق است.
 */
const props = withDefaults(
  defineProps<{
    variant?: 'primary' | 'ghost' | 'danger'
    size?: 'md' | 'lg'
    type?: 'button' | 'submit' | 'reset'
    loading?: boolean
    disabled?: boolean
    iconOnly?: boolean
    label?: string
  }>(),
  { variant: 'primary', size: 'md', type: 'button', loading: false, disabled: false, iconOnly: false },
)

const classes = computed(() => [
  props.variant === 'primary' ? 'btn-primary' : props.variant === 'danger' ? 'btn-danger' : 'btn-ghost',
  props.size === 'lg' ? 'btn-lg' : '',
  props.iconOnly ? 'aspect-square px-0' : '',
])
</script>

<template>
  <button
    :type="type"
    :class="classes"
    :disabled="disabled || loading"
    :aria-busy="loading || undefined"
    :aria-label="iconOnly ? label : undefined"
    :title="iconOnly ? label : undefined"
  >
    <span
      v-if="loading"
      class="hk-spin inline-block size-4 rounded-full border-2 border-current border-t-transparent"
      aria-hidden="true"
    />
    <slot />
  </button>
</template>

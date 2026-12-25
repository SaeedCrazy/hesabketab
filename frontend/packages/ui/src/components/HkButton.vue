<script setup lang="ts">
import { computed, ref, watch } from 'vue'

/**
 * دکمه (btn-primary، btn-ghost، btn-danger از ONE CAFE). دکمهٔ فقط‌آیکونی باید `label` (از i18n) داشته باشد و
 * همان aria-label می‌شود (۰۱ §۵-۲۳-۱۰). دکمهٔ نوشته‌دار وقتی `label` می‌گیرد که چند تای هم‌نامش در صفحه هست («ویرایش» هر ردیف)؛
 * `label` با همان نوشته آغاز می‌شود تا فرمان صوتی هم آن را پیدا کند. `size="lg"` هدف لمسی ≥ ۴۴px صندوق است.
 *
 * دکمهٔ در حال کار `disabled` نمی‌شود، چون مرورگر فوکوس دکمهٔ `disabled` را رها می‌کند و کاربر صفحه‌کلید به آغاز صفحه می‌افتد؛
 * `aria-disabled` دارد و کلیک آن به جایی نمی‌رسد. دکمه‌ای که با همان کلیک خاموش می‌شود هم تا فوکوس دارد همین‌طور است.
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

const button = ref<HTMLButtonElement | null>(null)
const held = ref(false)
watch(
  () => props.disabled,
  (disabled) => {
    held.value = disabled && button.value !== null && document.activeElement === button.value
  },
)
const inert = computed(() => props.loading || held.value)
function onClick(event: MouseEvent): void {
  if (!inert.value) return
  event.preventDefault() // دکمهٔ submit
  event.stopImmediatePropagation()
}

const classes = computed(() => [
  props.variant === 'primary' ? 'btn-primary' : props.variant === 'danger' ? 'btn-danger' : 'btn-ghost',
  props.size === 'lg' ? 'btn-lg' : '',
  props.iconOnly ? 'aspect-square px-0' : '',
])
</script>

<template>
  <button
    ref="button"
    :type="type"
    :class="classes"
    :disabled="disabled && !held"
    :aria-disabled="inert || undefined"
    :aria-busy="loading || undefined"
    :aria-label="label"
    :title="iconOnly ? label : undefined"
    @click="onClick"
    @blur="held = false"
  >
    <span
      v-if="loading"
      class="hk-spin inline-block size-4 rounded-full border-2 border-current border-t-transparent"
      aria-hidden="true"
    />
    <slot />
  </button>
</template>

<script setup lang="ts">
import { computed, provide, useId } from 'vue'
import { FORM_FIELD_KEY } from '../composables/form-field.ts'

/**
 * برچسب، راهنما و خطای یک فیلد. کنترل درونی (HkInput، HkSelect، HkAmountInput، HkJalaliDateInput) id و
 * aria-describedby و aria-invalid را از همین‌جا می‌گیرد؛ خطای سرور (`errors[].pointer`) به `error` نگاشت می‌شود.
 */
const props = withDefaults(
  defineProps<{ label: string; hint?: string; error?: string | null; required?: boolean; labelHidden?: boolean }>(),
  { error: null, required: false, labelHidden: false },
)

const id = useId()
const hintId = `${id}-hint`
const errorId = `${id}-error`
const invalid = computed(() => Boolean(props.error))
const describedBy = computed(() => {
  const ids = [props.error ? errorId : '', props.hint ? hintId : ''].filter((x) => x !== '')
  return ids.length > 0 ? ids.join(' ') : undefined
})

provide(FORM_FIELD_KEY, { id, describedBy, invalid, required: computed(() => props.required) })
</script>

<template>
  <div class="relative flex flex-col gap-1.5">
    <label :for="id" class="text-sm font-medium text-secondary" :class="labelHidden ? 'sr-only' : ''">
      {{ label }}<span v-if="required" class="text-danger" aria-hidden="true"> *</span>
    </label>
    <slot :id="id" :described-by="describedBy" :invalid="invalid" />
    <p v-if="hint" :id="hintId" class="text-xs text-muted">{{ hint }}</p>
    <p v-if="error" :id="errorId" class="text-xs font-medium text-danger" aria-live="polite">{{ error }}</p>
  </div>
</template>

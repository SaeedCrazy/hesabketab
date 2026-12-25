<script setup lang="ts" generic="V extends string">
import { ChevronDown } from '@lucide/vue'
import { computed, inject } from 'vue'
import { FORM_FIELD_KEY } from '../composables/form-field.ts'

defineOptions({ inheritAttrs: false })

/** فهرست کشویی بومی (دسترس‌پذیری و صفحه‌کلید پیش‌فرض مرورگر) با ظاهر field */
const model = defineModel<V>({ required: true })
const props = withDefaults(defineProps<{ options: readonly { value: V; label: string }[]; invalid?: boolean }>(), {
  invalid: false,
})

const field = inject(FORM_FIELD_KEY, null)
const isInvalid = computed(() => props.invalid || (field?.invalid.value ?? false))
</script>

<template>
  <span class="relative block">
    <select
      v-bind="$attrs"
      :id="field?.id"
      v-model="model"
      class="field appearance-none pe-10"
      :class="isInvalid ? 'field-invalid' : ''"
      :aria-invalid="isInvalid || undefined"
      :aria-describedby="field?.describedBy.value"
      :aria-required="field?.required.value || undefined"
    >
      <option v-for="option in options" :key="option.value" :value="option.value">{{ option.label }}</option>
    </select>
    <ChevronDown class="pointer-events-none absolute inset-y-0 end-3 my-auto size-4 text-muted" aria-hidden="true" />
  </span>
</template>

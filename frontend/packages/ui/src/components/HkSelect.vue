<script setup lang="ts" generic="V extends string">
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
  <select
    v-bind="$attrs"
    :id="field?.id"
    v-model="model"
    class="field pe-8"
    :class="isInvalid ? 'field-invalid' : ''"
    :aria-invalid="isInvalid || undefined"
    :aria-describedby="field?.describedBy.value"
    :aria-required="field?.required.value || undefined"
  >
    <option v-for="option in options" :key="option.value" :value="option.value">{{ option.label }}</option>
  </select>
</template>

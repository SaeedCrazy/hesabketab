<script setup lang="ts">
import { computed, inject } from 'vue'
import { FORM_FIELD_KEY } from '../composables/form-field.ts'

defineOptions({ inheritAttrs: false })

const model = defineModel<string>({ default: '' })
const props = withDefaults(
  defineProps<{ type?: string; invalid?: boolean; dir?: 'ltr' | 'rtl' | 'auto'; size?: 'md' | 'lg' }>(),
  { type: 'text', invalid: false, size: 'md' },
)

const field = inject(FORM_FIELD_KEY, null)
const isInvalid = computed(() => props.invalid || (field?.invalid.value ?? false))
</script>

<template>
  <input
    v-bind="$attrs"
    :id="field?.id"
    v-model="model"
    :type="type"
    :dir="dir"
    class="field"
    :class="[isInvalid ? 'field-invalid' : '', size === 'lg' ? 'h-12 text-base' : '']"
    :aria-invalid="isInvalid || undefined"
    :aria-describedby="field?.describedBy.value"
    :aria-required="field?.required.value || undefined"
  />
</template>

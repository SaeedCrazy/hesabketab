<script setup lang="ts">
import { computed, inject } from 'vue'
import { FORM_FIELD_KEY } from '../composables/form-field.ts'

defineOptions({ inheritAttrs: false })

/** متن چندخطی با همان ظاهر و همان پیوند HkFormField */
const model = defineModel<string>({ default: '' })
const props = withDefaults(defineProps<{ rows?: number; invalid?: boolean }>(), { rows: 3, invalid: false })

const field = inject(FORM_FIELD_KEY, null)
const isInvalid = computed(() => props.invalid || (field?.invalid.value ?? false))
</script>

<template>
  <textarea
    v-bind="$attrs"
    :id="field?.id"
    v-model="model"
    dir="auto"
    :rows="rows"
    class="field h-auto py-2.5 leading-6"
    :class="isInvalid ? 'field-invalid' : ''"
    :aria-invalid="isInvalid || undefined"
    :aria-describedby="field?.describedBy.value"
    :aria-required="field?.required.value || undefined"
  />
</template>

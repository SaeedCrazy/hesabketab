<script setup lang="ts">
import type { IsoDate } from '@hk/api-client'
import { HkFormField, HkJalaliDateInput } from '@hk/ui'
import { computed, ref, watch } from 'vue'

/** فیلد تاریخ همهٔ فرم‌ها: شمسی روی صفحه، ISO میلادی در DTO */
const model = defineModel<IsoDate | null>({ default: null })
/** نوشته‌ای که مقدار نشد. فرمی که این فیلد در آن اختیاری است باید آن را بپرسد، وگرنه «ننوشته» با «اشتباه نوشته» یکی می‌شود. */
const invalid = defineModel<boolean>('invalid', { default: false })
const props = defineProps<{ label: string; hint?: string; error?: string | null; required?: boolean }>()

const typed = ref<string | null>(null)
watch(typed, (message) => (invalid.value = message !== null), { immediate: true })
const shown = computed(() => typed.value ?? props.error ?? null)
</script>

<template>
  <HkFormField :label="label" :hint="hint" :error="shown" :required="required">
    <HkJalaliDateInput v-model="model" v-model:error="typed" />
  </HkFormField>
</template>

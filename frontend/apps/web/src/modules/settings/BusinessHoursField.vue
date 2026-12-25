<script setup lang="ts">
import { HkCheckbox, HkFormField, HkInput } from '@hk/ui'
import { useI18n } from 'vue-i18n'
import type { BusinessHours } from './setting-kinds.ts'

const model = defineModel<BusinessHours>({ required: true })
defineProps<{ disabled?: boolean }>()
const { t } = useI18n()

/** هفتهٔ ایرانی از شنبه آغاز می‌شود؛ عددها ISO هستند. */
const DAYS = [6, 7, 1, 2, 3, 4, 5] as const
function toggle(day: number, off: boolean): void {
  const others = model.value.weekend.filter((one) => one !== day)
  model.value = { ...model.value, weekend: (off ? [...others, day] : others).sort((a, b) => a - b) }
}
</script>

<template>
  <div class="flex flex-col gap-3">
    <div class="flex flex-wrap gap-4">
      <HkFormField :label="t('settings.hours.start')">
        <HkInput
          type="time"
          dir="ltr"
          :model-value="model.start"
          :disabled="disabled"
          @update:model-value="(start: string) => (model = { ...model, start })"
        />
      </HkFormField>
      <HkFormField :label="t('settings.hours.end')">
        <HkInput
          type="time"
          dir="ltr"
          :model-value="model.end"
          :disabled="disabled"
          @update:model-value="(end: string) => (model = { ...model, end })"
        />
      </HkFormField>
    </div>
    <fieldset>
      <legend class="text-sm font-medium text-secondary">{{ t('settings.hours.weekend') }}</legend>
      <div class="flex flex-wrap gap-x-5">
        <HkCheckbox
          v-for="day in DAYS"
          :key="day"
          :label="t(`settings.hours.day.d${day}`)"
          :model-value="model.weekend.includes(day)"
          :disabled="disabled"
          @update:model-value="(off: boolean) => toggle(day, off)"
        />
      </div>
    </fieldset>
  </div>
</template>

<script setup lang="ts">
import type { Amount } from '@hk/api-client'
import { HkAmountInput, HkFormField } from '@hk/ui'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { usePrefsStore } from '../stores/prefs.ts'

/**
 * فیلد مبلغ همهٔ فرم‌ها. مقدار همیشه رشتهٔ ریالی خود DTO است؛ واحد نمایش فقط شکل نوشتن است و کنار فیلد دیده می‌شود، پس تومان و
 * ریال با هم اشتباه نمی‌شود.
 */
const model = defineModel<Amount | null>({ default: null })
/** نوشته‌ای که مقدار نشد. فرمی که این فیلد در آن اختیاری است باید آن را بپرسد، وگرنه «ننوشته» با «اشتباه نوشته» یکی می‌شود. */
const invalid = defineModel<boolean>('invalid', { default: false })
const props = defineProps<{ label: string; hint?: string; error?: string | null; required?: boolean }>()

const { t, locale } = useI18n()
const prefs = usePrefsStore()
const typed = ref<string | null>(null)
watch(typed, (message) => (invalid.value = message !== null), { immediate: true })
const shown = computed(() => typed.value ?? props.error ?? null)
</script>

<template>
  <HkFormField :label="label" :hint="hint" :error="shown" :required="required">
    <HkAmountInput
      v-model="model"
      v-model:error="typed"
      :unit="prefs.displayUnit"
      :unit-label="t(`common.units.${prefs.displayUnit}`)"
      :digits="locale === 'en' ? 'latin' : 'fa'"
    />
  </HkFormField>
</template>

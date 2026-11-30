<script setup lang="ts">
import { MoneyError, convertUnit, equals, formatAmount, parseAmount, type Amount } from '@hk/money'
import { computed, inject, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { FORM_FIELD_KEY } from '../composables/form-field.ts'

defineOptions({ inheritAttrs: false })

/**
 * ورود مبلغ (۰۱ §۵-۲۳-۸): واحد جلوی کاربر است، هر سه نوع رقم پذیرفته می‌شود، جداکنندهٔ هزارگان هنگام تایپ
 * گذاشته می‌شود و خروجی **همیشه** رشتهٔ دهدهی به واحد پایه (ریال) است. تومان دقیقاً ×۱۰ می‌شود و دقت بیش از
 * minor_unit رد می‌شود (گرد نمی‌شود). خطا با `v-model:error` به HkFormField می‌رسد.
 */
const model = defineModel<Amount | null>({ default: null })
const error = defineModel<string | null>('error', { default: null })
const props = withDefaults(
  defineProps<{
    unit?: 'IRR' | 'IRT'
    minorUnit?: number
    digits?: 'fa' | 'latin'
    unitLabel?: string
    size?: 'md' | 'lg'
  }>(),
  { unit: 'IRR', minorUnit: 0, digits: 'fa', size: 'md' },
)

const { t } = useI18n()
const field = inject(FORM_FIELD_KEY, null)
const text = ref('')
const invalid = computed(() => Boolean(error.value) || (field?.invalid.value ?? false))

const display = (value: Amount | null): string =>
  value === null ? '' : formatAmount(convertUnit(value, 'IRR', props.unit), { digits: props.digits, negative: 'minus' })

watch(
  () => [model.value, props.unit] as const,
  ([value]) => {
    if (!sameAmount(safeParse(text.value), value)) text.value = display(value)
  },
  { immediate: true },
)

function sameAmount(a: Amount | null | undefined, b: Amount | null): boolean {
  if (a === undefined) return false
  if (a === null || b === null) return a === null && b === null
  return equals(a, b)
}

function safeParse(input: string): Amount | null | undefined {
  if (input.trim() === '') return null
  try {
    return parseAmount(input, { unit: props.unit, minorUnit: props.minorUnit })
  } catch {
    return undefined
  }
}

function onInput(event: Event): void {
  const target = event.target as HTMLInputElement
  text.value = target.value
  // جداکنندهٔ هزارگان هنگام تایپ، فقط وقتی ورودی عدد صحیح کامل است (مکان‌نما به انتها می‌رود)
  const value = safeParse(target.value)
  if (value !== undefined && value !== null && !/[.\u{066B}]/u.test(target.value)) {
    const formatted = display(value)
    if (formatted !== target.value) {
      text.value = formatted
      target.value = formatted
    }
  }
  if (value !== undefined) error.value = null
}

function commit(): void {
  if (text.value.trim() === '') {
    model.value = null
    error.value = null
    return
  }
  try {
    const value = parseAmount(text.value, { unit: props.unit, minorUnit: props.minorUnit })
    model.value = value
    error.value = null
    text.value = display(value)
  } catch (e) {
    model.value = null
    error.value = e instanceof MoneyError && e.code === 'precision' ? t('ui.amount.precision') : t('ui.amount.invalid')
  }
}
</script>

<template>
  <div class="relative">
    <input
      v-bind="$attrs"
      :id="field?.id"
      :value="text"
      type="text"
      inputmode="decimal"
      dir="ltr"
      autocomplete="off"
      class="field num ps-16 text-end"
      :class="[invalid ? 'field-invalid' : '', size === 'lg' ? 'h-12 text-base' : '']"
      :aria-invalid="invalid || undefined"
      :aria-describedby="field?.describedBy.value"
      :aria-required="field?.required.value || undefined"
      @input="onInput"
      @blur="commit"
      @keydown.enter="commit"
    />
    <span
      v-if="unitLabel"
      class="pointer-events-none absolute inset-y-0 end-3 flex items-center text-xs text-muted"
      aria-hidden="true"
      >{{ unitLabel }}</span
    >
  </div>
</template>

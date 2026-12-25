<script setup lang="ts">
import {
  FA_GROUP_SEPARATOR,
  FA_MINUS,
  MoneyError,
  convertUnit,
  equals,
  formatAmount,
  parseAmount,
  tryParseAmount,
  type Amount,
} from '@hk/money'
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
/** متن کنونی را همین فیلد گروه‌بندی کرده است؛ پس جداکننده‌هایش مال ماست و می‌شود برداشتشان */
let ours = true
/** متنی که مبلغ نیست کنار پیام خطا می‌ماند تا کاربر همان را درست کند */
let refused = false
const invalid = computed(() => Boolean(error.value) || (field?.invalid.value ?? false))

const display = (value: Amount | null): string =>
  value === null ? '' : formatAmount(convertUnit(value, 'IRR', props.unit), { digits: props.digits, negative: 'minus' })

watch(
  () => [model.value, props.unit] as const,
  ([value]) => {
    if (value === null && refused) return
    if (!sameAmount(safeParse(text.value), value)) show(display(value))
  },
  { immediate: true },
)

function show(next: string): void {
  text.value = next
  ours = true
  refused = false
}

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

const SEPARATOR = /[,\u{066C}\u{060C}\u{2019}'_\s]/gu
const DIGIT = /\p{Nd}/gu
const WHOLE = /^([^\p{Nd}]*)(\p{Nd}+)((?:[.\u{066B}]\p{Nd}*)?\)?)$/u
const countDigits = (value: string): number => (value.match(DIGIT) ?? []).length

/** تکه‌ای که با همین کلید به متن آمد. متن چسبانده همه‌اش تازه است، حتی اگر شبیه متن پیشین باشد. */
function typed(before: string, after: string, inputType: string): string {
  if (/^insert(?:From|Replacement)/u.test(inputType)) return after
  let head = 0
  while (head < before.length && before[head] === after[head]) head += 1
  let tail = 0
  while (tail < before.length - head && before[before.length - 1 - tail] === after[after.length - 1 - tail]) tail += 1
  return after.slice(head, after.length - tail)
}

/** `۱٬۲۳۴5` ← `۱۲٬۳۴۵`. جداکنندهٔ ما با هر کلید از نو گذاشته می‌شود؛ علامت و بخش اعشار همان می‌ماند که کاربر نوشته است. */
function regroup(input: string): string | null {
  const parts = WHOLE.exec(input.replace(SEPARATOR, ''))
  if (parts === null) return null
  const [, sign = '', digits = '', rest = ''] = parts
  const whole = tryParseAmount(digits)
  if (whole === null) return null
  const minus = props.digits === 'fa' ? FA_MINUS : '-'
  return sign.replace(/^[-\u{2212}]$/u, minus) + formatAmount(whole, { digits: props.digits }) + rest
}

/** مکان‌نما پس از همان رقمی می‌ماند که پیش از گروه‌بندی پس از آن بود. */
function caretAfter(digits: number, value: string): number {
  if (digits <= 0) return Math.max(0, value.search(/\p{Nd}/u))
  let seen = 0
  for (let at = 0; at < value.length; at += 1) {
    if (/\p{Nd}/u.test(value.charAt(at))) seen += 1
    if (seen === digits) return at + 1
  }
  return value.length
}

function onInput(event: Event): void {
  const target = event.target as HTMLInputElement
  const raw = target.value
  const separated = typed(text.value, raw, (event as InputEvent).inputType).search(SEPARATOR) >= 0
  // جداکننده‌ای که خود کاربر گذاشته بی‌خبر برداشته نمی‌شود: «۱,۵» شاید یک و نیم باشد. تا گروه‌ها درست نشوند متن همان می‌ماند.
  ours = (ours && !separated) || safeParse(unify(raw)) !== undefined
  const grouped = ours ? regroup(raw) : null
  if (grouped !== null && grouped !== raw) {
    const caret = target.selectionStart ?? raw.length
    const after = countDigits(raw.slice(caret))
    target.value = grouped
    const at = caret === raw.length ? grouped.length : caretAfter(countDigits(grouped) - after, grouped)
    target.setSelectionRange(at, at)
  }
  text.value = grouped ?? raw
  refused = false
  if (safeParse(text.value) !== undefined) error.value = null
}

/** جداکننده‌ای که پیش‌تر گذاشته‌ایم با جداکنندهٔ خود کاربر یکی می‌شود: `۱٬۲۳۴,500` همان `1,234,500` است که دارد نوشته می‌شود. */
function unify(raw: string): string {
  const own = props.digits === 'fa' ? FA_GROUP_SEPARATOR : ','
  const theirs = new Set((raw.match(SEPARATOR) ?? []).filter((mark) => mark !== own))
  const [only] = theirs
  return theirs.size === 1 && only !== undefined ? raw.split(own).join(only) : raw
}

/** نتیجه: آیا متن فیلد پذیرفته شد */
function commit(): boolean {
  if (text.value.trim() === '') {
    model.value = null
    error.value = null
    return true
  }
  try {
    const value = parseAmount(text.value, { unit: props.unit, minorUnit: props.minorUnit })
    model.value = value
    error.value = null
    show(display(value))
    return true
  } catch (e) {
    refused = true
    model.value = null
    error.value = e instanceof MoneyError && e.code === 'precision' ? t('ui.amount.precision') : t('ui.amount.invalid')
    return false
  }
}

/** Enter مبلغ را می‌گیرد و فرم را می‌فرستد؛ مبلغ نادرست فرم را نگه می‌دارد. */
function onEnter(event: KeyboardEvent): void {
  if (!commit()) event.preventDefault()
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
      @keydown.enter="onEnter"
    />
    <span
      v-if="unitLabel"
      class="pointer-events-none absolute inset-y-0 end-3 flex items-center text-xs text-muted"
      aria-hidden="true"
      >{{ unitLabel }}</span
    >
  </div>
</template>

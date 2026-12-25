<script setup lang="ts" generic="V extends string">
import { faSearchKey } from '@hk/text'
import { computed, inject, nextTick, ref, useId, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { FORM_FIELD_KEY } from '../composables/form-field.ts'

defineOptions({ inheritAttrs: false })

/**
 * انتخاب از فهرست بلند با تایپ (الگوی combobox در ARIA 1.2؛ ۰۱ §۵-۲۳-۱۰): جست‌وجو رقم و حرف فارسی و عربی را یکی می‌بیند،
 * پیکان و Enter انتخاب می‌کند و Esc فقط فهرست را می‌بندد. متنی که هیچ گزینه‌ای نیست انتخاب نمی‌شود.
 */
const model = defineModel<V | null>({ default: null })
const props = withDefaults(
  defineProps<{
    options: readonly { readonly value: V; readonly label: string; readonly search?: string }[]
    invalid?: boolean
    disabled?: boolean
  }>(),
  { invalid: false, disabled: false },
)

const SHOWN = 50
const { t } = useI18n()
const field = inject(FORM_FIELD_KEY, null)
const id = useId()
const text = ref('')
const typing = ref(false)
const open = ref(false)
const active = ref(0)
const list = ref<HTMLElement | null>(null)
const input = ref<HTMLInputElement | null>(null)
const isInvalid = computed(() => props.invalid || (field?.invalid.value ?? false))

const selected = computed(() => props.options.find((option) => option.value === model.value))
const found = computed(() => {
  const words = typing.value ? faSearchKey(text.value).split(' ').filter(Boolean) : []
  const matches = props.options.filter((option) => {
    const key = faSearchKey(`${option.label} ${option.search ?? ''}`)
    return words.every((word) => key.includes(word))
  })
  return { shown: matches.slice(0, SHOWN), hidden: Math.max(0, matches.length - SHOWN) }
})

watch(
  () => [selected.value?.label, open.value] as const,
  () => {
    if (!open.value) text.value = selected.value?.label ?? ''
  },
  { immediate: true },
)

function show(): void {
  if (props.disabled || open.value) return
  typing.value = false
  active.value = Math.max(
    0,
    found.value.shown.findIndex((option) => option.value === model.value),
  )
  open.value = true
  void nextTick(reveal)
}
function hide(): void {
  open.value = false
  typing.value = false
}
function onInput(event: Event): void {
  text.value = (event.target as HTMLInputElement).value
  open.value = true
  typing.value = true
  active.value = 0
}
function pick(value: V): void {
  model.value = value
  hide()
  input.value?.dispatchEvent(new Event('change', { bubbles: true })) // پنجرهٔ دربرگیرنده می‌فهمد فرم دست خورده است
}
/** پاک کردن متن یعنی «هیچ‌کدام»؛ متن نیمه‌کاره به انتخاب پیشین برمی‌گردد. */
function onBlur(): void {
  if (open.value && typing.value && text.value.trim() === '') model.value = null
  hide()
}
function reveal(): void {
  list.value?.parentElement?.scrollIntoView({ block: 'nearest' })
  list.value?.querySelector('[data-active]')?.scrollIntoView({ block: 'nearest' })
}
function onKeydown(event: KeyboardEvent): void {
  const last = found.value.shown.length - 1
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    if (!open.value) return show()
    const step = event.key === 'ArrowDown' ? 1 : -1
    active.value = Math.min(last, Math.max(0, active.value + step))
    void nextTick(reveal)
  } else if (event.key === 'Enter' && open.value) {
    event.preventDefault() // فرم فرستاده نمی‌شود، گزینه انتخاب می‌شود
    const option = found.value.shown[active.value]
    if (option !== undefined) pick(option.value)
  } else if (event.key === 'Escape' && open.value) {
    event.preventDefault()
    event.stopPropagation() // پنجره‌ای که این فیلد در آن است باز می‌ماند
    hide()
  }
}
</script>

<template>
  <div class="relative">
    <input
      v-bind="$attrs"
      :id="field?.id"
      ref="input"
      type="text"
      role="combobox"
      dir="auto"
      autocomplete="off"
      aria-autocomplete="list"
      class="field"
      :class="isInvalid ? 'field-invalid' : ''"
      :value="text"
      :disabled="disabled"
      :aria-expanded="open"
      :aria-controls="`${id}-list`"
      :aria-activedescendant="open && found.shown.length > 0 ? `${id}-${active}` : undefined"
      :aria-invalid="isInvalid || undefined"
      :aria-describedby="field?.describedBy.value"
      :aria-required="field?.required.value || undefined"
      @focus="($event.target as HTMLInputElement).select()"
      @click="show"
      @input="onInput"
      @blur="onBlur"
      @keydown="onKeydown"
    />
    <div v-show="open" class="card absolute inset-x-0 z-40 mt-1 max-h-52 overflow-y-auto bg-overlay p-1">
      <ul :id="`${id}-list`" ref="list" role="listbox" :aria-label="t('ui.combobox.options')">
        <!-- mousedown پیش از blur می‌آید؛ با click فهرست پیش از انتخاب بسته می‌شد -->
        <li
          v-for="(option, index) in open ? found.shown : []"
          :id="`${id}-${index}`"
          :key="option.value"
          role="option"
          :aria-selected="option.value === model"
          :data-active="index === active || undefined"
          class="flex min-h-11 cursor-pointer items-center rounded-lg px-3 py-2 text-sm text-default"
          :class="index === active ? 'bg-hover' : ''"
          @mousedown.prevent="pick(option.value)"
          @mousemove="active = index"
        >
          {{ option.label }}
        </li>
      </ul>
      <p v-if="found.shown.length === 0" class="px-3 py-2 text-sm text-muted" role="status">
        {{ t('ui.combobox.nothing') }}
      </p>
      <p v-if="found.hidden > 0" class="px-3 py-2 text-xs text-muted">{{ t('ui.combobox.more') }}</p>
    </div>
  </div>
</template>

<script setup lang="ts" generic="V extends string">
import { nextTick, ref } from 'vue'

/**
 * انتخاب‌گر قطعه‌ای (Segmented از ONE CAFE) با معنای `radiogroup`: tabindex چرخان و پیکان‌ها (در RTL، پیکان
 * چپ گزینهٔ بعدی است)، Home و End (۰۱ §۵-۲۳-۱۰).
 */
const model = defineModel<V>({ required: true })
const props = defineProps<{ options: readonly { value: V; label: string }[]; label: string }>()

const buttons = ref<HTMLButtonElement[]>([])

function select(index: number): void {
  const option = props.options[index]
  if (!option) return
  model.value = option.value
  void nextTick(() => buttons.value[index]?.focus())
}

function onKeydown(event: KeyboardEvent, index: number): void {
  const rtl = getComputedStyle(event.currentTarget as Element).direction === 'rtl'
  const n = props.options.length
  const next = { ArrowLeft: rtl ? 1 : -1, ArrowRight: rtl ? -1 : 1, ArrowDown: 1, ArrowUp: -1 } as Record<
    string,
    number
  >
  if (event.key in next) {
    event.preventDefault()
    select((index + (next[event.key] ?? 0) + n) % n)
  } else if (event.key === 'Home') {
    event.preventDefault()
    select(0)
  } else if (event.key === 'End') {
    event.preventDefault()
    select(n - 1)
  }
}
</script>

<template>
  <div role="radiogroup" :aria-label="label" class="inline-flex rounded-xl border border-field bg-sunken p-1">
    <button
      v-for="(option, index) in options"
      :key="option.value"
      ref="buttons"
      type="button"
      role="radio"
      :aria-checked="model === option.value"
      :tabindex="model === option.value ? 0 : -1"
      class="rounded-lg px-3.5 py-1.5 text-sm"
      :class="model === option.value ? 'bg-brand font-medium text-on-brand' : 'text-secondary hover:bg-hover'"
      @click="select(index)"
      @keydown="onKeydown($event, index)"
    >
      {{ option.label }}
    </button>
  </div>
</template>

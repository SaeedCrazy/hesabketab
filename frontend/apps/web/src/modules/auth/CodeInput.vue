<script setup lang="ts">
import { toLatinDigits } from '@hk/text'
import { HkInput } from '@hk/ui'

/** کد یک‌بارمصرف؛ رقم فارسی و عربی و فاصله‌ای که با چسباندن می‌آید پذیرفته می‌شود. گوشی کد پیامک را خودش پیشنهاد می‌دهد. */
const model = defineModel<string>({ default: '' })
withDefaults(defineProps<{ letters?: boolean }>(), { letters: false })

function clean(value: string): void {
  model.value = toLatinDigits(value).replace(/\s+/gu, '')
}
</script>

<template>
  <HkInput
    :model-value="model"
    size="lg"
    dir="ltr"
    class="num text-center tracking-widest"
    name="one-time-code"
    :inputmode="letters ? 'text' : 'numeric'"
    :autocomplete="letters ? 'off' : 'one-time-code'"
    autocapitalize="off"
    spellcheck="false"
    @update:model-value="clean"
  />
</template>

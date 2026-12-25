<script setup lang="ts">
import { HkAlert, HkButton, HkCheckbox } from '@hk/ui'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'

/** کدهای بازیابی فقط همین یک بار دیده می‌شود؛ در فایل، حافظه یا گزارش مرورگر نوشته نمی‌شود مگر خود کاربر بخواهد. */
defineProps<{ codes: readonly string[] }>()
const emit = defineEmits<{ done: [] }>()
const { t } = useI18n()
const kept = ref(false)
const copied = ref(false)

async function copy(codes: readonly string[]): Promise<void> {
  await navigator.clipboard.writeText(codes.join('\n')).then(
    () => (copied.value = true),
    () => (copied.value = false),
  )
}
</script>

<template>
  <div class="flex flex-col gap-5">
    <HkAlert tone="warning" :title="t('auth.recovery.title')">{{ t('auth.recovery.text') }}</HkAlert>
    <ul
      dir="ltr"
      class="num grid grid-cols-2 gap-2 rounded-xl bg-sunken p-4 text-center text-sm text-strong select-all"
    >
      <li v-for="code in codes" :key="code">{{ code }}</li>
    </ul>
    <HkButton variant="ghost" @click="copy(codes)">
      {{ copied ? t('auth.recovery.copied') : t('auth.recovery.copy') }}
    </HkButton>
    <p class="sr-only" role="status">{{ copied ? t('auth.recovery.copied') : '' }}</p>
    <HkCheckbox v-model="kept" :label="t('auth.recovery.kept')" />
    <HkButton size="lg" :disabled="!kept" @click="emit('done')">{{ t('auth.recovery.next') }}</HkButton>
  </div>
</template>

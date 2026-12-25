<script setup lang="ts">
import { onScopeDispose, ref } from 'vue'
import { useI18n } from 'vue-i18n'

/** تا نشست و نخستین صفحه برسد. همین نشانه‌گذاری در `index.html` هم هست تا پیش از رسیدن خود برنامه هم صفحه خالی نباشد. */
const { t } = useI18n()
const slow = ref(false)
const timer = setTimeout(() => (slow.value = true), 6000)
onScopeDispose(() => clearTimeout(timer))
</script>

<template>
  <div class="grid min-h-screen place-content-center gap-2 bg-base px-6 text-center" role="status">
    <p class="text-2xl font-extrabold text-strong">{{ t('common.appName') }}</p>
    <p class="text-sm text-secondary">{{ slow ? t('common.slow') : t('common.starting') }}</p>
  </div>
</template>

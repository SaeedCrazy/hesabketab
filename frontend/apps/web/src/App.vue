<script setup lang="ts">
import { HkToastHost } from '@hk/ui'
import { watchEffect } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import ShellLayout from './layouts/ShellLayout.vue'
import { usePrefsStore } from './stores/prefs.ts'

const route = useRoute()
const { t } = useI18n()
usePrefsStore()

watchEffect(() => {
  const key = route.meta.titleKey
  document.title = key ? `${t(key)} | ${t('common.appName')}` : t('common.appName')
})
</script>

<template>
  <ShellLayout v-if="route.meta.layout !== 'blank' && route.matched.length > 0">
    <RouterView />
  </ShellLayout>
  <RouterView v-else />
  <HkToastHost />
</template>

<script setup lang="ts">
import { HkToastHost } from '@hk/ui'
import { watchEffect } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'

const route = useRoute()
const { t } = useI18n()
watchEffect(() => {
  document.title = route.meta.titleKey ? `${t(route.meta.titleKey)} | ${t('common.appName')}` : t('common.appName')
})
</script>

<template>
  <RouterView />
  <HkToastHost />
</template>

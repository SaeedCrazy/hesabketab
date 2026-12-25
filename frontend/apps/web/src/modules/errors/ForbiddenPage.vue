<script setup lang="ts">
import { HkEmptyState } from '@hk/ui'
import { Lock } from '@lucide/vue'
import { useI18n } from 'vue-i18n'

const { t } = useI18n()
</script>

<template>
  <div class="card mx-auto w-full max-w-md" data-testid="forbidden">
    <HkEmptyState :icon="Lock" :title="t('shell.forbidden.title')" :text="t('shell.forbidden.text')">
      <RouterLink to="/" class="btn-primary mt-2">{{ t('shell.notFound.home') }}</RouterLink>
    </HkEmptyState>
  </div>
</template>

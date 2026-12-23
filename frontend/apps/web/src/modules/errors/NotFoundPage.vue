<script setup lang="ts">
import { HkEmptyState } from '@hk/ui'
import { MapPinOff } from '@lucide/vue'
import { useI18n } from 'vue-i18n'

const { t } = useI18n()
</script>

<template>
  <main class="grid min-h-screen place-items-center bg-base px-6">
    <div class="card w-full max-w-md">
      <h1 class="sr-only">{{ t('shell.notFound.title') }}</h1>
      <HkEmptyState :icon="MapPinOff" :title="t('shell.notFound.title')" :text="t('shell.notFound.text')">
        <RouterLink to="/" class="btn-primary mt-2">{{ t('shell.notFound.home') }}</RouterLink>
      </HkEmptyState>
      <p class="pb-6 text-center text-sm text-muted" data-testid="status-code"><bdi dir="ltr" class="num">۴۰۴</bdi></p>
    </div>
  </main>
</template>

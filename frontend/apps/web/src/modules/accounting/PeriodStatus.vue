<script setup lang="ts">
import type { components } from '@hk/api-client'
import { HkBadge } from '@hk/ui'
import { useI18n } from 'vue-i18n'
import { useNames } from '../../composables/names.ts'
import { PERIOD_TONE, type Period } from './fiscal.ts'

/** وضعیت یک دوره، قفل بخش‌ها و درخواست باز کردنی که در راه است */
defineProps<{ period: Period; request: components['schemas']['ApprovalRequestSummary'] | undefined }>()
const { t } = useI18n()
const names = useNames()
</script>

<template>
  <div>
    <HkBadge :tone="PERIOD_TONE[period.status]">{{ t(`accounting.period.state.${period.status}`) }}</HkBadge>
    <span v-for="lock in period.module_locks" :key="lock.module" class="mt-1 block text-xs text-muted">
      {{ t('accounting.period.moduleLock', { module: names.module(lock.module) }) }}
    </span>
    <span v-if="request" class="mt-1 block text-xs text-muted">
      {{ t(`accounting.unlock.state.${request.status === 'approved' ? 'approved' : 'pending'}`) }}
    </span>
  </div>
</template>

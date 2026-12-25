<script setup lang="ts">
import { HkAlert } from '@hk/ui'
import { useI18n } from 'vue-i18n'
import { useNames } from '../../composables/names.ts'
import type { Conflict } from './members.ts'

/** دو کاری که بهتر است یک نفر با هم انجام ندهد؛ هشدار است و کار انجام شده است. */
defineProps<{ conflicts: readonly Conflict[] }>()
const { t } = useI18n()
const { permission } = useNames()
</script>

<template>
  <HkAlert v-if="conflicts.length > 0" tone="warning" :title="t('settings.sod.title')">
    <ul class="list-disc ps-5">
      <li v-for="item in conflicts" :key="item.rule_id + (item.company_id ?? '')">
        {{ t('settings.sod.pair', { a: permission(item.permission_a), b: permission(item.permission_b) }) }}
      </li>
    </ul>
  </HkAlert>
</template>

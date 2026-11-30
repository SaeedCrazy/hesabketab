<script setup lang="ts">
import type { Amount } from '@hk/money'
import HkBadge from './HkBadge.vue'
import HkMoney from './HkMoney.vue'

/** کارت آماری (StatCard از ONE CAFE) با formatAmount به‌جای formatMoney (D-23 بند ۴)؛ بی RollingNumber در liteMode */
withDefaults(
  defineProps<{
    label: string
    amount: Amount
    unit?: 'IRR' | 'IRT'
    unitLabel?: string
    change?: string
    trend?: 'up' | 'down'
    hint?: string
  }>(),
  { unit: 'IRR', trend: 'up' },
)
</script>

<template>
  <div class="card p-5 sm:p-6">
    <p class="text-sm text-secondary">{{ label }}</p>
    <p class="mt-3 text-2xl font-bold tracking-tight text-strong">
      <HkMoney :amount="amount" :unit="unit" :unit-label="unitLabel" />
    </p>
    <div class="mt-3 flex h-6 items-center gap-2 text-xs">
      <HkBadge v-if="change" :tone="trend === 'up' ? 'success' : 'danger'">
        <bdi dir="ltr" class="num">{{ change }}</bdi>
      </HkBadge>
      <span v-if="hint" class="text-muted">{{ hint }}</span>
    </div>
  </div>
</template>

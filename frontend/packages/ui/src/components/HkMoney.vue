<script setup lang="ts">
import { formatAmount, isNegative, type Amount } from '@hk/money'
import { computed } from 'vue'

/**
 * نمایش مبلغ (۰۱ §۵-۲۳-۸): رشتهٔ دهدهی دقیق، ارقام فارسی با `٬` و `٫`، تومان دقیق، منفی با منها یا پرانتز،
 * ارقام جدولی (`num`) و جزیرهٔ LTR تا علامت و پرانتز در متن RTL جابه‌جا نشوند.
 */
const props = withDefaults(
  defineProps<{
    amount: Amount
    unit?: 'IRR' | 'IRT'
    digits?: 'fa' | 'latin'
    negative?: 'minus' | 'parens'
    unitLabel?: string
    minFractionDigits?: number
  }>(),
  { unit: 'IRR', digits: 'fa', negative: 'parens', minFractionDigits: 0 },
)

const text = computed(() =>
  formatAmount(props.amount, {
    displayUnit: props.unit,
    digits: props.digits,
    negative: props.negative,
    minFractionDigits: props.minFractionDigits,
  }),
)
const negative = computed(() => isNegative(props.amount))
</script>

<template>
  <span class="inline-flex items-baseline gap-1" :data-negative="negative || undefined">
    <bdi dir="ltr" class="num">{{ text }}</bdi>
    <span v-if="unitLabel" class="text-xs text-muted">{{ unitLabel }}</span>
  </span>
</template>

<script setup lang="ts">
import { toAmount } from '@hk/money'
import { HkStatCard } from '@hk/ui'
import { ArrowLeft } from '@lucide/vue'
import { useI18n } from 'vue-i18n'
import { usePrefsStore } from '../../stores/prefs.ts'

const { t } = useI18n()
const prefs = usePrefsStore()

const cards = [
  { key: 'cash', amount: toAmount('2486500000'), change: '+12%', trend: 'up' },
  { key: 'receivable', amount: toAmount('815250000'), change: '-3%', trend: 'down' },
  { key: 'payable', amount: toAmount('402900000'), change: '+4%', trend: 'up' },
] as const
</script>

<template>
  <div class="flex flex-col gap-6">
    <h2 class="text-xl font-bold text-strong">{{ t('home.dashboard.welcome') }}</h2>
    <div class="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
      <HkStatCard
        v-for="card in cards"
        :key="card.key"
        :label="t(`home.dashboard.${card.key}`)"
        :amount="card.amount"
        :unit="prefs.displayUnit"
        :unit-label="t(`common.units.${prefs.displayUnit}`)"
        :change="card.change"
        :trend="card.trend"
      />
    </div>
    <RouterLink to="/ledger/journal" class="btn-ghost w-fit">
      {{ t('home.dashboard.openJournal') }}
      <ArrowLeft class="size-4" aria-hidden="true" />
    </RouterLink>
    <p class="text-xs text-muted">{{ t('common.phase0Notice') }}</p>
  </div>
</template>

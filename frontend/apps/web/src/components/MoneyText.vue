<script setup lang="ts">
import type { Amount } from '@hk/api-client'
import { HkMoney } from '@hk/ui'
import { useI18n } from 'vue-i18n'
import { usePrefsStore } from '../stores/prefs.ts'

/** نمایش مبلغ در صفحه‌ها: رشتهٔ ریالی DTO با واحدی که کاربر برگزیده است و نام همان واحد کنارش. */
defineProps<{ amount: Amount }>()
const { t, locale } = useI18n()
const prefs = usePrefsStore()
</script>

<template>
  <HkMoney
    :amount="amount"
    :unit="prefs.displayUnit"
    :unit-label="t(`common.units.${prefs.displayUnit}`)"
    :digits="locale === 'en' ? 'latin' : 'fa'"
  />
</template>

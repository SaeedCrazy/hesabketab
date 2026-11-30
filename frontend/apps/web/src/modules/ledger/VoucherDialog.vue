<script setup lang="ts">
import type { IsoDate } from '@hk/jalali'
import type { Amount } from '@hk/money'
import { HkAmountInput, HkButton, HkFormField, HkInput, HkJalaliDateInput, HkModal, HkSelect, toast } from '@hk/ui'
import { normalizeFaText } from '@hk/text'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { usePrefsStore } from '../../stores/prefs.ts'
import type { AccountKey } from './sample-data.ts'

/**
 * فرم نمونهٔ «سند جدید»: HkFormField با خطا، تاریخ جلالی، مبلغ با واحد صریح و حساب. ذخیره فقط پیش‌نویس محلی
 * نمایشی است (فاز ۱: `POST /api/v1/ledger/vouchers` با Idempotency-Key و نگاشت `errors[].pointer` به فیلد).
 */
const open = defineModel<boolean>('open', { required: true })

const { t } = useI18n()
const prefs = usePrefsStore()

const date = ref<IsoDate | null>(null)
const dateError = ref<string | null>(null)
const account = ref<AccountKey>('cash')
const amount = ref<Amount | null>(null)
const amountError = ref<string | null>(null)
const description = ref('')
const descriptionError = ref<string | null>(null)

const accounts = computed(() =>
  (['cash', 'bank', 'sales', 'vat', 'rent', 'receivable'] as const).map((value) => ({
    value,
    label: t(`ledger.journal.accounts.${value}`),
  })),
)

watch(open, (value) => {
  if (value) {
    date.value = null
    amount.value = null
    description.value = ''
    dateError.value = amountError.value = descriptionError.value = null
  }
})

function save(): void {
  if (!date.value && !dateError.value) dateError.value = t('common.required')
  if (!amount.value && !amountError.value) amountError.value = t('common.required')
  const text = normalizeFaText(description.value)
  descriptionError.value = text === '' ? t('common.required') : null
  if (dateError.value || amountError.value || descriptionError.value) {
    toast(t('ledger.journal.voucher.invalid'), 'error')
    return
  }
  open.value = false
  toast(t('ledger.journal.voucher.saved'), 'success')
}
</script>

<template>
  <HkModal v-model:open="open" :title="t('ledger.journal.voucher.title')">
    <form id="voucher-form" class="flex flex-col gap-4" novalidate @submit.prevent="save">
      <HkFormField :label="t('ledger.journal.voucher.date')" :error="dateError" required>
        <HkJalaliDateInput v-model="date" v-model:error="dateError" name="date" />
      </HkFormField>
      <HkFormField :label="t('ledger.journal.voucher.account')" required>
        <HkSelect v-model="account" :options="accounts" name="account" />
      </HkFormField>
      <HkFormField
        :label="`${t('ledger.journal.voucher.amount')} (${t(`common.units.${prefs.displayUnit}`)})`"
        :error="amountError"
        required
      >
        <HkAmountInput
          v-model="amount"
          v-model:error="amountError"
          :unit="prefs.displayUnit"
          :unit-label="t(`common.units.${prefs.displayUnit}`)"
          name="amount"
        />
      </HkFormField>
      <HkFormField
        :label="t('ledger.journal.voucher.description')"
        :hint="t('ledger.journal.voucher.descriptionHint')"
        :error="descriptionError"
        required
      >
        <HkInput v-model="description" name="description" maxlength="100" />
      </HkFormField>
    </form>
    <template #footer>
      <HkButton variant="ghost" @click="open = false">{{ t('common.actions.cancel') }}</HkButton>
      <HkButton type="submit" form="voucher-form">{{ t('common.actions.save') }}</HkButton>
    </template>
  </HkModal>
</template>

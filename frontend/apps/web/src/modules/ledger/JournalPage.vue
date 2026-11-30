<script setup lang="ts">
import { formatJalali } from '@hk/jalali'
import {
  HkButton,
  HkCard,
  HkEmptyState,
  HkFormField,
  HkInput,
  HkLoadingState,
  HkMoney,
  HkSegmented,
  HkTable,
  type HkColumn,
} from '@hk/ui'
import { faSearchKey, toPersianDigits } from '@hk/text'
import { FilePlus2, SearchX } from '@lucide/vue'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { usePrefsStore } from '../../stores/prefs.ts'
import { loadJournal, totals, withRunningBalance, type JournalLine, type JournalRow } from './sample-data.ts'
import VoucherDialog from './VoucherDialog.vue'

/**
 * صفحهٔ نمونهٔ دفتر روزنامه: جدول با مبلغ دقیق (ارقام فارسی، `٬`، پرانتز برای منفی، ارقام جدولی)، تاریخ جلالی،
 * جست‌وجو با کلید نرمال‌شدهٔ فارسی (`faSearchKey`، هم‌ارز SQL)، واحد نمایش ریال/تومان، حالت بارگذاری و خالی.
 */
const { t } = useI18n()
const prefs = usePrefsStore()

const lines = ref<readonly JournalLine[]>([])
const loading = ref(true)
const query = ref('')
const voucherOpen = ref(false)

onMounted(async () => {
  lines.value = await loadJournal()
  loading.value = false
})

const filtered = computed(() => {
  const key = faSearchKey(query.value)
  if (key === '') return lines.value
  return lines.value.filter((l) =>
    faSearchKey(`${l.description} ${t(`ledger.journal.accounts.${l.account}`)}`).includes(key),
  )
})
const rows = computed<JournalRow[]>(() => withRunningBalance(filtered.value))
const sum = computed(() => totals(filtered.value))

const columns = computed<HkColumn[]>(() => [
  { key: 'voucher', label: t('ledger.journal.columns.number'), numeric: true },
  { key: 'date', label: t('ledger.journal.columns.date'), numeric: true },
  { key: 'account', label: t('ledger.journal.columns.account'), rowHeader: true },
  { key: 'description', label: t('ledger.journal.columns.description') },
  { key: 'debit', label: t('ledger.journal.columns.debit'), numeric: true },
  { key: 'credit', label: t('ledger.journal.columns.credit'), numeric: true },
  { key: 'balance', label: t('ledger.journal.columns.balance'), numeric: true },
])

const unitOptions = computed(() => [
  { value: 'IRR' as const, label: t('common.units.IRR') },
  { value: 'IRT' as const, label: t('common.units.IRT') },
])
</script>

<template>
  <div class="flex flex-col gap-6">
    <HkCard :title="t('ledger.journal.title')" :subtitle="t('ledger.journal.subtitle')" :padded="false">
      <template #actions>
        <HkButton data-testid="new-voucher" @click="voucherOpen = true">
          <FilePlus2 class="size-4" aria-hidden="true" />{{ t('ledger.journal.newVoucher') }}
        </HkButton>
      </template>

      <div class="flex flex-wrap items-end gap-4 px-5 pb-4 sm:px-6">
        <div class="min-w-56 flex-1">
          <HkFormField :label="t('ledger.journal.filter')">
            <HkInput v-model="query" type="search" data-testid="journal-filter" />
          </HkFormField>
        </div>
        <HkSegmented v-model="prefs.displayUnit" :options="unitOptions" :label="t('ledger.journal.unit')" />
      </div>

      <div class="px-5 pb-5 sm:px-6">
        <HkLoadingState v-if="loading" :label="t('ledger.journal.loading')" />
        <HkTable
          v-else
          :columns="columns"
          :rows="rows"
          :row-key="(r: JournalRow) => r.id"
          :caption="t('ledger.journal.caption')"
          data-testid="journal-table"
        >
          <template #cell-voucher="{ row }"
            ><bdi dir="ltr" class="num">{{ toPersianDigits(String(row.voucher)) }}</bdi></template
          >
          <template #cell-date="{ row }">{{ formatJalali(row.date) }}</template>
          <template #cell-account="{ row }">{{ t(`ledger.journal.accounts.${row.account}`) }}</template>
          <template #cell-debit="{ row }"><HkMoney :amount="row.debit" :unit="prefs.displayUnit" /></template>
          <template #cell-credit="{ row }"><HkMoney :amount="row.credit" :unit="prefs.displayUnit" /></template>
          <template #cell-balance="{ row }"
            ><HkMoney :amount="row.balance" :unit="prefs.displayUnit" negative="parens"
          /></template>
          <template #empty>
            <HkEmptyState :icon="SearchX" :title="t('ledger.journal.empty')" :text="t('ledger.journal.emptyHint')" />
          </template>
          <template v-if="rows.length > 0" #footer>
            <tr>
              <th scope="row" colspan="4" class="px-4 py-3 text-start text-sm text-strong">
                {{ t('ledger.journal.total') }}
              </th>
              <td class="px-4 py-3 text-end text-strong" data-testid="total-debit">
                <HkMoney :amount="sum.debit" :unit="prefs.displayUnit" />
              </td>
              <td class="px-4 py-3 text-end text-strong" data-testid="total-credit">
                <HkMoney :amount="sum.credit" :unit="prefs.displayUnit" />
              </td>
              <td class="px-4 py-3" />
            </tr>
          </template>
        </HkTable>
      </div>
    </HkCard>
    <p class="text-xs text-muted">{{ t('common.phase0Notice') }}</p>
    <VoucherDialog v-model:open="voucherOpen" />
  </div>
</template>

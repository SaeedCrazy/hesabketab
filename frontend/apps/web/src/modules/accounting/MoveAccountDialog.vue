<script setup lang="ts">
import { useApi } from '@hk/auth'
import { HkAlert, HkCombobox, HkFormField, HkInput, HkModal } from '@hk/ui'
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useFormat } from '../../composables/format.ts'
import { useSubmit } from '../../composables/submit.ts'
import { isUnder, type Account, type AccountNode } from './chart.ts'

/** بردن حساب زیر گروه دیگر؛ سندهای آن دست نمی‌خورند و فقط جای حساب در گزارش‌ها عوض می‌شود. */
const props = defineProps<{ node: AccountNode; accounts: readonly AccountNode[] }>()
const emit = defineEmits<{ close: []; moved: [account: Account] }>()
const { t } = useI18n()
const { digits } = useFormat()
const api = useApi()

const target = ref<string | null>(null)
const code = ref('')
const tried = ref(false)
const parents = computed(() =>
  props.accounts
    .filter(
      (item) =>
        item.kind === 'group' &&
        item.is_active &&
        item.account_type === props.node.account_type &&
        item.level === props.node.level - 1 && // هر سطح فقط زیر سطح بالاتر خودش می‌نشیند
        item.id !== props.node.parent_id &&
        !isUnder(props.accounts, item.id, props.node.id),
    )
    .map((item) => ({ value: item.id, label: `${digits(item.code)} ${item.name}`, search: item.code })),
)
const move = useSubmit(
  async (key: string) => {
    const parent = props.accounts.find((item) => item.id === target.value)
    if (parent === undefined) throw new Error('no parent')
    const { data } = await api.POST('/api/v1/ledger/accounts/{id}/move', {
      params: { path: { id: props.node.id }, header: { 'Idempotency-Key': key } },
      body: { new_parent_id: parent.id, ...(code.value.trim() === '' ? {} : { new_code: code.value }) },
    })
    return data
  },
  (moved) => emit('moved', moved),
)
function submit(): void {
  tried.value = true
  if (target.value !== null) void move.submit()
}
</script>

<template>
  <HkModal open :title="t('accounting.move.title')" :close-on-scrim="false" @update:open="emit('close')">
    <form class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <p class="text-sm leading-7 text-secondary">{{ t('accounting.move.text') }}</p>
      <HkAlert v-if="parents.length === 0" :live="false">{{ t('accounting.move.nowhere') }}</HkAlert>
      <HkFormField
        v-else
        :label="t('accounting.move.target')"
        :error="tried && target === null ? t('common.required') : move.errorAt('/new_parent_id')"
        required
      >
        <HkCombobox v-model="target" :options="parents" />
      </HkFormField>
      <HkFormField
        :label="`${t('accounting.move.code')} (${t('common.optional')})`"
        :hint="t('accounting.move.codeHint')"
        :error="move.errorAt('/new_code')"
        class="max-w-xs"
      >
        <HkInput v-model="code" dir="ltr" inputmode="numeric" maxlength="40" autocomplete="off" />
      </HkFormField>
      <ProblemNotice
        v-if="move.problem.value"
        :problem="move.problem.value"
        :pointers="['/new_parent_id', '/new_code']"
      />
      <FormActions
        :label="t('accounting.move.action')"
        :disabled="parents.length === 0"
        :pending="move.pending.value"
        :slow="move.slow.value"
        cancel
        @cancel="emit('close')"
      />
    </form>
  </HkModal>
</template>

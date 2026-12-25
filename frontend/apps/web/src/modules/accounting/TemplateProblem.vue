<script setup lang="ts">
import { HkProblem } from '@hk/api-client'
import { HkAlert } from '@hk/ui'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useFormat } from '../../composables/format.ts'
import { useTextOr } from '../../composables/maybe-text.ts'

/** قالبی که به کار نرفت: علت به زبان ساده، و اگر حساب‌هایی مزاحم‌اند نام همان حساب‌ها */
const props = defineProps<{ problem: unknown }>()
const { t } = useI18n()
const textOr = useTextOr()
const { digits } = useFormat()

const refused = computed(() => {
  const found = props.problem
  if (!(found instanceof HkProblem) || !found.is('ledger.coa.template_not_applicable')) return null
  const { reason, accounts } = found.params
  const text = textOr(`accounting.setup.refused.${String(reason)}`, null)
  if (text === null) return null
  return { text, accounts: Array.isArray(accounts) ? accounts.map((code) => digits(String(code))) : [] }
})
</script>

<template>
  <HkAlert v-if="refused" tone="danger" :title="t('accounting.setup.refusedTitle')">
    <p>{{ refused.text }}</p>
    <ul v-if="refused.accounts.length > 0" class="flex flex-wrap gap-2 pt-1">
      <li v-for="code in refused.accounts" :key="code">
        <bdi dir="ltr" class="num font-bold">{{ code }}</bdi>
      </li>
    </ul>
  </HkAlert>
  <ProblemNotice v-else-if="problem" :problem="problem" />
</template>

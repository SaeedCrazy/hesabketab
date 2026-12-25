<script setup lang="ts">
import { useApi } from '@hk/auth'
import { HkFormField, HkInput, HkModal } from '@hk/ui'
import { ref, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag } from '../../app/queries.ts'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useSubmit } from '../../composables/submit.ts'
import { nextCode, type BranchRow, type CompanyRow } from './companies.ts'

const open = defineModel<boolean>('open', { required: true })
const props = defineProps<{ company: CompanyRow; branch: BranchRow | null; others: readonly BranchRow[] }>()
const emit = defineEmits<{ saved: []; stale: [] }>()

const { t } = useI18n()
const api = useApi()
const row = shallowRef<BranchRow | null>(null)
const name = ref('')
const code = ref('')
const tried = ref(false)

const save = useSubmit(
  async (key: string) => {
    if (row.value !== null) {
      const params = { path: { id: row.value.id }, header: { 'If-Match': etag(row.value), 'Idempotency-Key': key } }
      return (await api.PATCH('/api/v1/core/branches/{id}', { params, body: { name: name.value } })).data
    }
    const { data } = await api.POST('/api/v1/core/branches', {
      params: { header: { 'Idempotency-Key': key } },
      body: { company_id: props.company.id, code: code.value, name: name.value },
    })
    return data
  },
  () => {
    open.value = false
    emit('saved')
  },
)
watch(
  open,
  (now) => {
    save.reset()
    if (!now) return
    row.value = props.branch
    name.value = props.branch?.name ?? ''
    code.value = props.branch?.code ?? nextCode(props.others)
    tried.value = false
  },
  { immediate: true },
)
const missing = (value: string): string | null => (tried.value && value.trim() === '' ? t('common.required') : null)
function submit(): void {
  tried.value = true
  if (name.value.trim() !== '' && code.value.trim() !== '') void save.submit()
}
</script>

<template>
  <HkModal
    v-model:open="open"
    :title="row === null ? t('settings.branch.createIn', { company: company.name }) : t('settings.branch.edit')"
    size="sm"
    :close-on-scrim="false"
  >
    <form class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <HkFormField :label="t('settings.branch.name')" :error="missing(name) ?? save.errorAt('/name')" required>
        <HkInput v-model="name" dir="auto" maxlength="200" autocomplete="off" />
      </HkFormField>
      <HkFormField
        v-if="row === null"
        :label="t('settings.company.code')"
        :hint="t('settings.company.codeHint')"
        :error="missing(code) ?? save.errorAt('/code')"
        required
      >
        <HkInput v-model="code" dir="ltr" maxlength="32" autocomplete="off" />
      </HkFormField>
      <ProblemNotice
        v-if="save.problem.value"
        :problem="save.problem.value"
        :pointers="['/name', '/code']"
        @retry="emit('stale')"
      />
      <FormActions
        :label="t('common.actions.save')"
        :pending="save.pending.value"
        :slow="save.slow.value"
        cancel
        @cancel="open = false"
      />
    </form>
  </HkModal>
</template>

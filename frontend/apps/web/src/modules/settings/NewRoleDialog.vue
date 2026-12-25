<script setup lang="ts">
import { useApi } from '@hk/auth'
import { HkFormField, HkInput, HkModal, HkSelect, HkTextarea } from '@hk/ui'
import { useQueryClient } from '@tanstack/vue-query'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useNames } from '../../composables/names.ts'
import { useSubmit } from '../../composables/submit.ts'
import type { RoleSummary } from './members.ts'

/** نقش تازه معمولاً کمی با یکی از نقش‌های آماده فرق دارد؛ پس مجوزها از آن کپی می‌شود و در صفحهٔ خود نقش عوض می‌شود. */
const open = defineModel<boolean>('open', { required: true })
const props = defineProps<{ roles: readonly RoleSummary[] }>()

const { t } = useI18n()
const api = useApi()
const router = useRouter()
const queries = useQueryClient()
const names = useNames()

const name = ref('')
const description = ref('')
const source = ref('')
const tried = ref(false)
const sources = computed(() => [
  { value: '', label: t('settings.newRole.empty') },
  ...props.roles.filter((role) => !role.grants_all).map((role) => ({ value: role.id, label: names.role(role) })),
])

const create = useSubmit(
  async (key: string) => {
    const from = props.roles.find((role) => role.id === source.value)
    const permissions =
      from === undefined
        ? []
        : (await api.GET('/api/v1/core/roles/{id}', { params: { path: { id: from.id } } })).data.permissions
    const { data } = await api.POST('/api/v1/core/roles', {
      params: { header: { 'Idempotency-Key': key } },
      body: {
        name: name.value,
        permissions,
        ...(description.value.trim() === '' ? {} : { description: description.value }),
      },
    })
    return data
  },
  async (role) => {
    await queries.invalidateQueries({ queryKey: ['core.roles'] })
    open.value = false
    await router.push(`/settings/roles/${role.id}`)
  },
)
watch(open, (now) => {
  create.reset()
  if (!now) return
  name.value = ''
  description.value = ''
  source.value = ''
  tried.value = false
})
function submit(): void {
  tried.value = true
  if (name.value.trim() !== '') void create.submit()
}
</script>

<template>
  <HkModal v-model:open="open" :title="t('settings.roles.create')" :close-on-scrim="false">
    <form class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <HkFormField
        :label="t('settings.roles.name')"
        :hint="t('settings.newRole.nameHint')"
        :error="tried && name.trim() === '' ? t('common.required') : create.errorAt('/name')"
        required
      >
        <HkInput v-model="name" dir="auto" maxlength="100" autocomplete="off" />
      </HkFormField>
      <HkFormField :label="`${t('settings.roles.text')} (${t('common.optional')})`">
        <HkTextarea v-model="description" :rows="2" maxlength="500" />
      </HkFormField>
      <HkFormField :label="t('settings.newRole.from')" :hint="t('settings.newRole.fromHint')">
        <HkSelect v-model="source" :options="sources" />
      </HkFormField>
      <ProblemNotice v-if="create.problem.value" :problem="create.problem.value" :pointers="['/name']" />
      <FormActions
        :label="t('settings.newRole.save')"
        :pending="create.pending.value"
        :slow="create.slow.value"
        cancel
        @cancel="open = false"
      />
    </form>
  </HkModal>
</template>

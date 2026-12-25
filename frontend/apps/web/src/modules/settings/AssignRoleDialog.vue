<script setup lang="ts">
import type { IsoDate, Uuid } from '@hk/api-client'
import { useApi, useCompany } from '@hk/auth'
import { HkButton, HkCheckbox, HkFormField, HkModal, HkSelect } from '@hk/ui'
import { useQuery } from '@tanstack/vue-query'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { REFERENCE } from '../../app/queries.ts'
import FormActions from '../../components/FormActions.vue'
import JalaliDateField from '../../components/JalaliDateField.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useNames } from '../../composables/names.ts'
import { useSubmit } from '../../composables/submit.ts'
import { startOfDay } from '../../composables/tehran.ts'
import ConflictNotice from './ConflictNotice.vue'
import { allRoles, type Conflict } from './members.ts'

/** دادن یک نقش، برای همهٔ کسب‌وکار یا فقط چند شرکت و شعبه، و اگر لازم است تا یک روز معین */
const open = defineModel<boolean>('open', { required: true })
const props = defineProps<{ memberId: Uuid }>()
const emit = defineEmits<{ assigned: [] }>()

const { t } = useI18n()
const api = useApi()
const names = useNames()
const company = useCompany()

const roleId = ref('')
const limited = ref<'all' | 'some'>('all')
const companies = ref<Record<string, boolean>>({})
const branches = ref<Record<string, boolean>>({})
const until = ref<IsoDate | null>(null)
const badUntil = ref(false)
const tried = ref(false)
const conflicts = ref<readonly Conflict[]>([])
const done = ref(false)

const roles = useQuery({
  queryKey: ['core.roles', 'all'],
  queryFn: ({ signal }) => allRoles(api, signal),
  staleTime: REFERENCE,
  enabled: open,
})
const options = computed(() => [
  { value: '', label: t('settings.assign.choose') },
  ...(roles.data.value ?? [])
    .filter((role) => role.is_active && !role.grants_all)
    .map((role) => ({ value: role.id, label: names.role(role) })),
])
const chosen = computed(() => roles.data.value?.find((role) => role.id === roleId.value))
const limits = computed(() => [
  { value: 'all' as const, label: t('settings.assign.everywhere') },
  { value: 'some' as const, label: t('settings.assign.somewhere') },
])
const companyIds = computed(() =>
  company.companies.filter(({ id }) => companies.value[id] === true).map(({ id }) => id),
)
const branchIds = computed(() => company.branches.filter(({ id }) => branches.value[id] === true).map(({ id }) => id))
const nowhere = computed(() => limited.value === 'some' && companyIds.value.length + branchIds.value.length === 0)

const assign = useSubmit(
  async (key: string) => {
    const role = chosen.value
    if (role === undefined) throw new Error('no role')
    const { data } = await api.POST('/api/v1/core/members/{id}/role-assignments', {
      params: { path: { id: props.memberId }, header: { 'Idempotency-Key': key } },
      body: {
        role_id: role.id,
        scopes: limited.value === 'all' ? null : { company_ids: companyIds.value, branch_ids: branchIds.value },
        // تا پایان همان روز به وقت تهران
        ...(until.value === null ? {} : { valid_to: startOfDay(until.value, 1) }),
      },
    })
    return data
  },
  (result) => {
    conflicts.value = result.warnings
    done.value = result.warnings.length > 0
    if (!done.value) open.value = false
    emit('assigned')
  },
)
watch(open, (now) => {
  assign.reset()
  if (!now) return
  roleId.value = ''
  limited.value = 'all'
  companies.value = {}
  branches.value = {}
  until.value = null
  tried.value = false
  done.value = false
})
function submit(): void {
  tried.value = true
  if (chosen.value !== undefined && !nowhere.value && !badUntil.value) void assign.submit()
}
</script>

<template>
  <HkModal v-model:open="open" :title="t('settings.member.addRole')" :close-on-scrim="false">
    <div v-if="done" class="flex flex-col gap-4">
      <p class="text-sm text-default">{{ t('settings.assign.done') }}</p>
      <ConflictNotice :conflicts="conflicts" />
      <HkButton class="self-start" @click="open = false">{{ t('common.actions.close') }}</HkButton>
    </div>
    <form v-else class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <HkFormField
        :label="t('settings.assign.role')"
        :hint="chosen ? names.roleText(chosen) : undefined"
        :error="tried && !chosen ? t('common.required') : null"
        required
      >
        <HkSelect v-model="roleId" :options="options" />
      </HkFormField>
      <HkFormField :label="t('settings.assign.where')">
        <HkSelect v-model="limited" :options="limits" />
      </HkFormField>
      <fieldset v-if="limited === 'some'">
        <legend class="text-sm font-medium text-secondary">{{ t('settings.assign.places') }}</legend>
        <template v-for="item in company.companies" :key="item.id">
          <HkCheckbox v-model="companies[item.id]" :label="item.name" />
          <div class="ps-8">
            <HkCheckbox
              v-for="branch in company.branches.filter((one) => one.company_id === item.id)"
              :key="branch.id"
              v-model="branches[branch.id]"
              :label="branch.name"
            />
          </div>
        </template>
        <p class="text-xs leading-6 text-muted">{{ t('settings.assign.branchHint') }}</p>
        <p v-if="tried && nowhere" class="text-xs font-medium text-danger" role="alert">
          {{ t('settings.assign.nowhere') }}
        </p>
      </fieldset>
      <JalaliDateField
        v-model="until"
        v-model:invalid="badUntil"
        :label="`${t('settings.assign.until')} (${t('common.optional')})`"
        :error="assign.errorAt('/valid_to')"
      />
      <ProblemNotice v-if="assign.problem.value" :problem="assign.problem.value" :pointers="['/valid_to']" />
      <FormActions
        :label="t('settings.assign.save')"
        :pending="assign.pending.value"
        :slow="assign.slow.value"
        cancel
        @cancel="open = false"
      />
    </form>
  </HkModal>
</template>

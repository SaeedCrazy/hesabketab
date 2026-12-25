<script setup lang="ts">
import type { Amount } from '@hk/api-client'
import { Access, useApi, useCompany, useSession } from '@hk/auth'
import { isNegative } from '@hk/money'
import { toLatinDigits } from '@hk/text'
import { HkButton, HkCheckbox, HkFormField, HkInput, HkModal, HkSelect } from '@hk/ui'
import { Plus, Trash2 } from '@lucide/vue'
import { useQuery } from '@tanstack/vue-query'
import { computed, ref, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag, REFERENCE } from '../../app/queries.ts'
import FormActions from '../../components/FormActions.vue'
import MoneyInput from '../../components/MoneyInput.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useFormat } from '../../composables/format.ts'
import { useNames } from '../../composables/names.ts'
import { useSubmit } from '../../composables/submit.ts'
import { DECIDE, decidingRoles } from './approvers.ts'
import { allMembers, allRoles } from './members.ts'
import { hasAmount, SUBJECTS, type Policy, type PolicyStep } from './policies.ts'

/**
 * «این کار تأیید چه کسی را می‌خواهد؟». هر مرحله یک نقش یا یک نفر است و مرحله‌ها پشت سر هم تأیید می‌شوند. سرور کسی را که مجوز تأیید
 * ندارد تأییدکننده نمی‌شمارد و این را تازه هنگام درخواست می‌گوید؛ پس این‌جا فقط کسانی انتخاب می‌شوند که می‌توانند تأیید کنند.
 */
interface StepForm {
  key: number
  /** `role:<id>` یا `user:<id>` */
  who: string
  count: string
}

const open = defineModel<boolean>('open', { required: true })
const props = defineProps<{ policy: Policy | null; subject?: string }>()
const emit = defineEmits<{ saved: []; stale: [] }>()

const { t } = useI18n()
const { digits } = useFormat()
const names = useNames()
const api = useApi()
const session = useSession()
const company = useCompany()

const row = shallowRef<Policy | null>(null)
const name = ref('')
const work = ref<string>(SUBJECTS[0].code)
const where = ref('')
const steps = ref<StepForm[]>([])
const distinct = ref(true)
const others = ref(true)
const hours = ref('')
const from = ref<Amount | null>(null)
const badFrom = ref(false)
const tried = ref(false)
let serial = 0

const roles = useQuery({
  queryKey: ['core.roles', 'all'],
  queryFn: ({ signal }) => allRoles(api, signal),
  staleTime: REFERENCE,
  enabled: computed(() => open.value && session.access.can('core.role.read')),
})
/** نقشی که مجوز تأیید ندارد. تا معلوم نشده، هیچ نقشی پنهان نمی‌ماند. */
const deciding = useQuery({
  queryKey: computed(() => ['core.roles', 'deciding', roles.data.value?.map((role) => [role.id, role.row_version])]),
  queryFn: ({ signal }) => decidingRoles(api, roles.data.value ?? [], signal),
  staleTime: REFERENCE,
  enabled: computed(() => open.value && roles.data.value !== undefined),
})
const unread = computed(() => roles.error.value ?? deciding.error.value ?? members.error.value)
function reread(): void {
  for (const query of [roles, deciding, members]) if (query.error.value) void query.refetch()
}
const cannot = (id: string): boolean => deciding.data.value?.has(id) === false
const members = useQuery({
  queryKey: ['core.members', 'approvers'],
  queryFn: ({ signal }) => allMembers(api, signal),
  staleTime: REFERENCE,
  enabled: computed(() => open.value && session.access.can('core.member.read')),
})
const approvers = computed(() => [
  { value: '', label: t('settings.policy.choose') },
  ...(roles.data.value ?? [])
    .filter((role) => role.is_active && !cannot(role.id))
    .map((role) => ({ value: `role:${role.id}`, label: t('settings.policy.role', { name: names.role(role) }) })),
  ...(members.data.value ?? []).flatMap((member) =>
    member.user_id === null || member.kind === 'service'
      ? []
      : [{ value: `user:${member.user_id}`, label: t('settings.policy.user', { name: member.display_name ?? '' }) }],
  ),
])
/** گزینه‌های یک مرحله با همان که اکنون در سیاست است، حتی اگر دیگر انتخاب‌کردنی نباشد؛ وگرنه فهرست خالی دیده می‌شد */
function optionsOf(who: string) {
  if (approvers.value.some(({ value }) => value === who)) return approvers.value
  const [kind, id] = [who.slice(0, who.indexOf(':')), who.slice(who.indexOf(':') + 1)]
  const role = roles.data.value?.find((one) => one.id === id)
  const label =
    kind === 'permission'
      ? names.permission(id)
      : role === undefined
        ? t('settings.policy.gone')
        : t('settings.policy.role', { name: names.role(role) })
  return [{ value: who, label }, ...approvers.value]
}
/** اعضایی که هنگام ذخیره معلوم شد مجوز تأیید ندارند */
const powerless = ref<ReadonlySet<string>>(new Set())
function whoError(who: string): string | null {
  if (who === '') return tried.value ? t('common.required') : null
  if (who.startsWith('role:') && cannot(who.slice(5))) return t('settings.policy.roleCannot')
  return powerless.value.has(who) ? t('settings.policy.userCannot') : null
}
const subjects = computed(() =>
  SUBJECTS.map(({ code }) => ({ value: code, label: t(`settings.policy.subject.${code}`) })),
)
const places = computed(() => [
  { value: '', label: t('settings.policy.everywhere') },
  ...company.companies.map((item) => ({ value: item.id, label: item.name })),
])

function whoOf(step: PolicyStep): string {
  if (step.approver_kind === 'permission') return `permission:${step.permission ?? ''}`
  return step.approver_kind === 'role' ? `role:${step.role_id ?? ''}` : `user:${step.user_id ?? ''}`
}
function add(step?: PolicyStep): void {
  serial += 1
  steps.value.push({
    key: serial,
    who: step === undefined ? '' : whoOf(step),
    count: digits(step?.min_approvals ?? 1),
  })
}
const number = (value: string): number | null => {
  const latin = toLatinDigits(value).trim()
  return /^[1-9]\d{0,5}$/u.test(latin) ? Number(latin) : null
}
const body = computed(() =>
  steps.value.flatMap(({ who, count }): PolicyStep[] => {
    const [kind, ...rest] = who.split(':')
    const id = rest.join(':')
    const min = number(count)
    if (id === '' || min === null) return []
    if (kind === 'permission') return [{ approver_kind: 'permission', permission: id, min_approvals: min }]
    return kind === 'role'
      ? [{ approver_kind: 'role', role_id: id as NonNullable<PolicyStep['role_id']>, min_approvals: min }]
      : [{ approver_kind: 'user', user_id: id as NonNullable<PolicyStep['user_id']>, min_approvals: min }]
  }),
)

/** نام کسی که در مرحله‌ای آمده ولی مجوز تأیید ندارد؛ کسی که دسترسی‌ها را نمی‌بیند از سرور خبر می‌گیرد */
async function findPowerless(): Promise<ReadonlySet<string>> {
  if (!session.access.can('core.role.read')) return new Set()
  const at = where.value === '' ? {} : { company: where.value }
  const found = new Set<string>()
  for (const who of new Set(steps.value.map((step) => step.who).filter((one) => one.startsWith('user:')))) {
    const member = members.data.value?.find((one) => `user:${one.user_id ?? ''}` === who)
    if (member === undefined) continue
    const params = { path: { id: member.id } }
    const { data } = await api.GET('/api/v1/core/members/{id}/effective-permissions', { params })
    if (!new Access(data.permissions).can(DECIDE, at)) found.add(who)
  }
  return found
}
const save = useSubmit(
  async (key: string) => {
    powerless.value = await findPowerless()
    if (powerless.value.size > 0) return false
    const shared = {
      name: name.value,
      steps: body.value,
      distinct_approvers: distinct.value,
      enforce_sod: others.value,
      expires_after_hours: number(hours.value),
      min_amount: hasAmount(work.value) ? from.value : null,
    }
    if (row.value !== null) {
      const params = { path: { id: row.value.id }, header: { 'If-Match': etag(row.value), 'Idempotency-Key': key } }
      await api.PATCH('/api/v1/core/approval-policies/{id}', { params, body: shared })
      return true
    }
    const at = company.companies.find((item) => item.id === where.value)
    await api.POST('/api/v1/core/approval-policies', {
      params: { header: { 'Idempotency-Key': key } },
      body: { ...shared, priority: 100, subject_type: work.value, company_id: at?.id ?? null },
    })
    return true
  },
  (saved) => {
    if (!saved) return
    open.value = false
    emit('saved')
  },
)
watch(
  open,
  (now) => {
    save.reset()
    if (!now) return
    const found = props.policy
    row.value = found
    work.value = found?.subject_type ?? props.subject ?? SUBJECTS[0].code
    name.value = found?.name ?? t(`settings.policy.subject.${work.value}`)
    where.value = found?.company_id ?? ''
    distinct.value = found?.distinct_approvers ?? true
    others.value = found?.enforce_sod ?? true
    hours.value = found?.expires_after_hours == null ? '' : digits(found.expires_after_hours)
    from.value = found?.min_amount ?? null
    steps.value = []
    for (const step of found?.steps ?? [undefined]) add(step)
    tried.value = false
    powerless.value = new Set()
  },
  { immediate: true },
)
watch(work, (now, before) => {
  // نامی که خود فرم گذاشته بود با کار تازه عوض می‌شود؛ نام نوشتهٔ کاربر نه
  if (name.value === t(`settings.policy.subject.${before}`)) name.value = t(`settings.policy.subject.${now}`)
})
/** سند همیشه مثبت است؛ مرز منفی یعنی «همهٔ سندها» و کاربر چیز دیگری در نظر داشته */
const fromError = computed(() =>
  from.value !== null && isNegative(from.value) ? t('settings.policy.fromNegative') : save.errorAt('/min_amount'),
)
const hoursError = computed(() =>
  hours.value.trim() !== '' && number(hours.value) === null ? t('settings.general.number') : null,
)
function submit(): void {
  tried.value = true
  const whole = body.value.length > 0 && body.value.length === steps.value.length
  const able = steps.value.every(({ who }) => !who.startsWith('role:') || !cannot(who.slice(5)))
  const amount = !hasAmount(work.value) || !(badFrom.value || (from.value !== null && isNegative(from.value)))
  if (name.value.trim() !== '' && whole && able && amount && hoursError.value === null) void save.submit()
}
</script>

<template>
  <HkModal
    v-model:open="open"
    :title="row === null ? t('settings.approvals.create') : t('settings.policy.edit')"
    :close-on-scrim="false"
  >
    <form class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <HkFormField v-if="row === null" :label="t('settings.policy.what')">
        <HkSelect v-model="work" :options="subjects" />
      </HkFormField>
      <HkFormField
        :label="t('settings.policy.name')"
        :error="tried && name.trim() === '' ? t('common.required') : save.errorAt('/name')"
        required
      >
        <HkInput v-model="name" dir="auto" maxlength="100" autocomplete="off" />
      </HkFormField>
      <HkFormField v-if="row === null" :label="t('settings.policy.where')">
        <HkSelect v-model="where" :options="places" />
      </HkFormField>
      <MoneyInput
        v-if="hasAmount(work)"
        v-model="from"
        v-model:invalid="badFrom"
        :label="`${t('settings.policy.from')} (${t('common.optional')})`"
        :hint="t('settings.policy.fromHint')"
        :error="fromError"
      />
      <fieldset class="flex flex-col gap-4">
        <legend class="mb-2 text-sm font-bold text-strong">{{ t('settings.policy.steps') }}</legend>
        <div v-for="(step, index) in steps" :key="step.key" class="flex flex-wrap items-start gap-3">
          <HkFormField
            class="min-w-48 flex-1"
            :label="t('settings.policy.step', { number: digits(index + 1) })"
            :error="whoError(step.who)"
            required
          >
            <HkSelect v-model="step.who" :options="optionsOf(step.who)" />
          </HkFormField>
          <HkFormField
            class="w-24"
            :label="t('settings.policy.count')"
            :error="number(step.count) === null ? t('settings.general.number') : null"
          >
            <HkInput v-model="step.count" dir="ltr" inputmode="numeric" autocomplete="off" />
          </HkFormField>
          <HkButton
            v-if="steps.length > 1"
            variant="ghost"
            icon-only
            class="mt-7"
            :label="t('settings.policy.removeStep', { number: digits(index + 1) })"
            @click="steps.splice(index, 1)"
          >
            <Trash2 class="size-4" aria-hidden="true" />
          </HkButton>
        </div>
        <HkButton v-if="steps.length < 10" variant="ghost" class="self-start" @click="add()">
          <Plus class="size-4" aria-hidden="true" />{{ t('settings.policy.addStep') }}
        </HkButton>
      </fieldset>
      <ProblemNotice v-if="unread" :problem="unread" :retry="t('common.actions.retry')" @retry="reread" />
      <div>
        <HkCheckbox v-model="others" :label="t('settings.policy.others')" :hint="t('settings.policy.othersHint')" />
        <HkCheckbox v-if="steps.length > 1" v-model="distinct" :label="t('settings.policy.distinct')" />
      </div>
      <HkFormField
        :label="`${t('settings.policy.hours')} (${t('common.optional')})`"
        :hint="t('settings.policy.hoursHint')"
        :error="hoursError ?? save.errorAt('/expires_after_hours')"
        class="max-w-xs"
      >
        <HkInput v-model="hours" dir="ltr" inputmode="numeric" autocomplete="off" />
      </HkFormField>
      <ProblemNotice
        v-if="save.problem.value"
        :problem="save.problem.value"
        :pointers="['/name', '/min_amount', '/expires_after_hours']"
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

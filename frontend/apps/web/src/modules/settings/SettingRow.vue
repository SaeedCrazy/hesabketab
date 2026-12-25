<script setup lang="ts">
import { useApi, useSession } from '@hk/auth'
import { toLatinDigits } from '@hk/text'
import { HkBadge, HkCheckbox, HkFormField, HkInput, HkSelect, toast } from '@hk/ui'
import { computed, nextTick } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag } from '../../app/queries.ts'
import ActionButton from '../../components/ActionButton.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useDraft } from '../../composables/draft.ts'
import { useFormat } from '../../composables/format.ts'
import { useSubmit } from '../../composables/submit.ts'
import BusinessHoursField from './BusinessHoursField.vue'
import { isBusinessHours, storedAt, unitOf, type Definition, type Place, type Setting } from './setting-kinds.ts'

/**
 * یک تنظیم در یک سطح (کل کسب‌وکار، شرکت یا شعبه). نخستین مقدار با `If-None-Match: *` نوشته می‌شود و پس از آن با نسخهٔ همان
 * ردیف؛ پس دو نفر هم‌زمان مقدار هم را بی‌خبر عوض نمی‌کنند.
 */
const props = defineProps<{ definition: Definition; setting: Setting; place: Place; reread: () => Promise<void> }>()

const { t } = useI18n()
const { digits } = useFormat()
const api = useApi()
const session = useSession()

const KEY = props.definition.key
const name = `setting.${KEY}`
const stored = computed(() => storedAt(props.setting, props.place))
const unit = unitOf(KEY, Number(stored.value?.value ?? props.setting.value))
const isNumber = typeof props.definition.default_value === 'number'
const options = computed(() =>
  (props.definition.enum_values ?? []).map((value) => ({ value, label: t(`${name}.value.${value}`) })),
)

interface Form {
  value: unknown
}
const show = (value: unknown): unknown => (isNumber ? digits(Number(value) / unit.factor) : value)
const draft = useDraft<{ row: Setting['stored'][number] | undefined; value: unknown }, Form>(
  () => ({ row: stored.value, value: stored.value?.value ?? props.setting.value }),
  { value: undefined },
  ({ value }) => ({ value: show(value) }),
)
const text = computed({
  get: () => (typeof draft.form.value.value === 'string' ? draft.form.value.value : ''),
  set: (value) => (draft.form.value = { value }),
})
const on = computed({
  get: () => draft.form.value.value === true,
  set: (value) => (draft.form.value = { value }),
})
const hours = computed({
  get: () => (isBusinessHours(draft.form.value.value) ? draft.form.value.value : null),
  set: (value) => (draft.form.value = { value }),
})
const typed = computed<unknown>(() => {
  if (!isNumber) return draft.form.value.value
  const value = toLatinDigits(text.value).trim()
  return /^\d{1,12}$/u.test(value) ? Number(value) * unit.factor : null
})
const wrong = computed(() => (isNumber && typed.value === null ? t('settings.general.number') : null))

const unitText = computed(() => (unit.name === 'none' ? '' : t(`settings.unit.${unit.name}`)))
const inUnit = (value: string | number): string => `${digits(Number(value) / unit.factor)} ${unitText.value}`.trim()
const range = computed(() => {
  const { min_value: min, max_value: max } = props.definition
  if (!isNumber || min === null || max === null || Number(min) % unit.factor !== 0) return ''
  return t('settings.general.range', { min: inUnit(min), max: inUnit(max) })
})
const allowed = computed(() => session.access.can(props.definition.write_permission) && !session.readOnly)

const save = useSubmit(
  async (key: string) => {
    const row = draft.base.value?.row
    // نخستین مقدار نسخه‌ای ندارد
    const version = row === undefined ? { 'If-None-Match': '*' } : { 'If-Match': etag(row) }
    return api.PUT('/api/v1/core/settings/{key}', {
      params: { path: { key: KEY }, header: { ...version, 'Idempotency-Key': key } },
      body: { ...props.place, value: typed.value },
    })
  },
  ({ data }) => {
    draft.take({ row: data, value: data.value })
    done()
  },
)
const reset = useSubmit(
  async (key: string) => {
    if (stored.value === undefined) throw new Error('nothing to remove')
    const { level, company_id: company, branch_id: branch } = props.place
    return api.DELETE('/api/v1/core/settings/{key}', {
      params: {
        path: { key: KEY },
        query: {
          level,
          ...(company == null ? {} : { company_id: company }),
          ...(branch == null ? {} : { branch_id: branch }),
        },
        header: { 'If-Match': etag(stored.value), 'Idempotency-Key': key },
      },
    })
  },
  () => {
    draft.take({ row: undefined, value: props.setting.default_value })
    done()
  },
)
function done(): void {
  toast(t('common.saved'), 'success')
  void props.reread()
}
/** کس دیگری همین تنظیم را عوض کرده است: نسخهٔ تازه جای نوشتهٔ کاربر می‌نشیند تا ذخیرهٔ بعدی روی آن باشد */
async function reload(): Promise<void> {
  await props.reread()
  await nextTick()
  draft.take({ row: stored.value, value: stored.value?.value ?? props.setting.value })
  save.reset()
  reset.reset()
}
const problem = computed(() => save.problem.value ?? reset.problem.value)
</script>

<template>
  <form
    class="flex flex-col gap-3 py-5 first:pt-0 last:pb-0"
    novalidate
    @submit.prevent="draft.dirty.value && wrong === null && save.submit()"
  >
    <div class="flex flex-wrap items-center gap-2">
      <h3 class="text-sm font-bold text-strong">{{ t(`${name}.title`) }}</h3>
      <HkBadge>{{ t(`settings.general.source.${setting.source}`) }}</HkBadge>
    </div>
    <p class="text-xs leading-6 text-muted">{{ t(`${name}.hint`) }}</p>
    <HkCheckbox
      v-if="definition.value_type === 'bool'"
      v-model="on"
      :label="on ? t('common.on') : t('common.off')"
      :aria-label="t(`${name}.title`)"
      :disabled="!allowed"
    />
    <BusinessHoursField v-else-if="hours" v-model="hours" :disabled="!allowed" />
    <HkFormField
      v-else
      :label="unitText === '' ? t(`${name}.title`) : t('settings.general.inUnit', { unit: unitText })"
      :label-hidden="unitText === ''"
      :hint="range"
      :error="wrong ?? save.errorAt('/value')"
      class="max-w-xs"
    >
      <HkSelect v-if="options.length > 0" v-model="text" :options="options" :disabled="!allowed" />
      <HkInput
        v-else
        v-model="text"
        dir="ltr"
        :inputmode="isNumber ? 'numeric' : undefined"
        :aria-label="t(`${name}.title`)"
        autocomplete="off"
        :disabled="!allowed"
      />
    </HkFormField>
    <p v-if="setting.platform_cap !== null" class="text-xs text-muted">
      {{ t('settings.general.cap', { value: inUnit(setting.platform_cap) }) }}
    </p>
    <ProblemNotice v-if="problem" :problem="problem" :pointers="['/value']" @retry="reload" />
    <div v-if="allowed && (draft.dirty.value || stored)" class="flex flex-wrap items-center gap-2">
      <ActionButton v-if="draft.dirty.value" type="submit" :loading="save.pending.value">
        {{ t('common.actions.save') }}
      </ActionButton>
      <ActionButton v-if="stored" variant="ghost" :loading="reset.pending.value" @click="reset.submit()">
        {{ t('settings.general.reset') }}
      </ActionButton>
    </div>
  </form>
</template>

<script setup lang="ts" generic="T">
import { HkButton, HkModal } from '@hk/ui'
import { watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useSubmit } from '../composables/submit.ts'
import ProblemNotice from './ProblemNotice.vue'

/** تأیید کاری که برگشتش سخت است؛ دکمهٔ آن نام خود کار را دارد، نه «بله». */
const open = defineModel<boolean>('open', { required: true })
const props = defineProps<{
  title: string
  text: string
  action: string
  run: (key: string) => Promise<T>
  danger?: boolean
}>()
const emit = defineEmits<{ done: [value: T]; stale: [] }>()

const { t } = useI18n()
const { submit, pending, problem, reset } = useSubmit(
  (key) => props.run(key),
  (value) => {
    open.value = false
    emit('done', value)
  },
)
watch(open, reset) // پس از بستن هم: پاسخ دیررس نباید پنجرهٔ بعدی را ببندد
function reload(): void {
  open.value = false
  emit('stale')
}
</script>

<template>
  <HkModal v-model:open="open" :title="title" size="sm">
    <div class="flex flex-col gap-4">
      <p class="text-sm leading-7 text-default">{{ text }}</p>
      <slot />
      <ProblemNotice v-if="problem" :problem="problem" @retry="reload" />
    </div>
    <template #footer>
      <HkButton variant="ghost" @click="open = false">{{ t('common.actions.cancel') }}</HkButton>
      <HkButton :variant="danger ? 'danger' : 'primary'" :loading="pending" @click="submit()">{{ action }}</HkButton>
    </template>
  </HkModal>
</template>

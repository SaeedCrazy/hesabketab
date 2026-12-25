<script setup lang="ts">
import { HkProblem } from '@hk/api-client'
import { HkAlert, HkButton } from '@hk/ui'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useProblemText } from '../composables/problems.ts'
import SetupTaskList from './SetupTaskList.vue'
import { tasksOf } from './setup-tasks.ts'

/**
 * خطای یک فرم یا فهرست. ۴۱۲ یعنی کس دیگری همین ردیف را عوض کرده است و کاربر نسخهٔ تازه را می‌خواند؛ کار راه‌اندازی باقی‌مانده
 * خطا نیست و به شکل فهرست کار نشان داده می‌شود.
 */
const props = defineProps<{ problem: unknown; retry?: string; pointers?: readonly string[] }>()
const emit = defineEmits<{ retry: [] }>()

const { t } = useI18n()
const textOf = useProblemText()

const text = computed(() => textOf(props.problem))
const known = computed(() => (props.problem instanceof HkProblem ? props.problem : null))
const tasks = computed(() => (known.value === null ? [] : tasksOf(known.value)))
const stale = computed(() => known.value?.status === 412)
/** خطای فیلدی که فرم خودش جایی برای نشان دادنش ندارد */
const others = computed(() =>
  (known.value?.errors ?? []).filter(
    ({ pointer }) => !(props.pointers ?? []).some((own) => pointer === own || pointer.startsWith(`${own}/`)),
  ),
)
const reference = computed(() => ((known.value?.status ?? 0) >= 500 ? known.value?.requestId : undefined))
</script>

<template>
  <HkAlert v-if="tasks.length > 0" tone="info" :title="t('common.setup.first')">
    <SetupTaskList :tasks="tasks" />
  </HkAlert>
  <HkAlert v-else tone="danger" :title="stale ? t('common.problem.stale') : text.title">
    <p>{{ stale ? t('common.problem.staleText') : text.detail }}</p>
    <ul v-if="others.length > 0" class="list-disc ps-5">
      <li v-for="item in others" :key="item.pointer + item.code">{{ item.detail }}</li>
    </ul>
    <p v-if="reference" class="text-xs">
      {{ t('common.problem.reference') }} <bdi dir="ltr">{{ reference }}</bdi>
    </p>
    <HkButton v-if="stale || retry" variant="ghost" class="mt-2" @click="emit('retry')">
      {{ stale ? t('common.problem.reload') : retry }}
    </HkButton>
  </HkAlert>
</template>

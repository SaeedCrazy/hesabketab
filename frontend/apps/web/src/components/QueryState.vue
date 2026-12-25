<script setup lang="ts">
import { HkAlert, HkButton, HkLoadingState } from '@hk/ui'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import type { Loadable } from '../app/queries.ts'
import { useProblemText } from '../composables/problems.ts'
import ProblemNotice from './ProblemNotice.vue'

/**
 * سه حالت هر دادهٔ سرور: در حال خواندن، نشد (با تلاش دوباره) و خود داده.
 *
 * دادهٔ خوانده‌شده تا خواندن بعدی می‌ماند: اگر خواندن دوبارهٔ پس‌زمینه یا صفحهٔ بعد فهرست نشود، فقط پیامی بالا یا پایین همان محتوا
 * می‌آید. فرم نیمه‌کاره و فوکوس کاربر در آن محتواست و با رفتن آن از دست می‌رفت.
 */
const props = defineProps<{
  query: Loadable | readonly Loadable[]
  /** محتوا خودش حالت خواندن را نشان می‌دهد (جدول با سرستون‌هایش) */
  ownLoading?: boolean
}>()
const { t } = useI18n()
const textOf = useProblemText()

const queries = computed(() => (Array.isArray(props.query) ? (props.query as Loadable[]) : [props.query as Loadable]))
const failed = computed(() => queries.value.filter((query) => query.error.value))
const missing = computed(() => failed.value.find((query) => query.data.value === undefined))
const outdated = computed(() => failed.value.find((query) => query.moreFailed?.value !== true))
const more = computed(() => failed.value.find((query) => query.moreFailed?.value === true))
const pending = computed(() => !props.ownLoading && queries.value.some((query) => query.isPending.value))

function retry(): void {
  for (const query of failed.value) if (query.moreFailed?.value !== true) void query.refetch()
}
</script>

<template>
  <ProblemNotice v-if="missing" :problem="missing.error.value" :retry="t('common.actions.retry')" @retry="retry" />
  <HkLoadingState v-else-if="pending" :label="t('common.loading')" />
  <template v-else>
    <HkAlert v-if="outdated" tone="warning" :title="t('common.problem.outdated')">
      <p>{{ textOf(outdated.error.value).detail }}</p>
      <HkButton variant="ghost" class="mt-2" @click="retry">{{ t('common.actions.retry') }}</HkButton>
    </HkAlert>
    <slot />
    <ProblemNotice v-if="more" :problem="more.error.value" :retry="t('common.actions.retry')" @retry="more.more?.()" />
  </template>
</template>

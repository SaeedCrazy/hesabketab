<script setup lang="ts">
import { CircleAlert, CircleCheck, Info, X } from '@lucide/vue'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { dismissToast, toasts, type ToastItem } from '../composables/toast.ts'

/**
 * میزبان اعلان (ToastHost از ONE CAFE): دو ناحیهٔ زنده — موفقیت و اطلاع `polite`، خطا `assertive` (۰۱ §۵-۲۳-۱۰).
 * ناحیه‌ها همیشه در DOM هستند تا صفحه‌خوان اعلان تازه را بشنود.
 */
const { t } = useI18n()
const polite = computed(() => toasts.filter((x) => x.kind !== 'error'))
const assertive = computed(() => toasts.filter((x) => x.kind === 'error'))
const ICONS = { success: CircleCheck, error: CircleAlert, info: Info } as const
const TONE = { success: 'text-success', error: 'text-danger', info: 'text-secondary' } as const
const groups = computed(
  () =>
    [
      { live: 'polite', items: polite.value },
      { live: 'assertive', items: assertive.value },
    ] as const satisfies readonly { live: 'polite' | 'assertive'; items: ToastItem[] }[],
)
</script>

<template>
  <div
    class="pointer-events-none fixed inset-x-0 bottom-6 z-[100] flex flex-col items-center gap-2 px-4"
    :aria-label="t('ui.toast.region')"
    role="region"
  >
    <div
      v-for="group in groups"
      :key="group.live"
      :aria-live="group.live"
      aria-atomic="false"
      class="flex w-full flex-col items-center gap-2"
    >
      <div
        v-for="item in group.items"
        :key="item.id"
        class="pointer-events-auto flex w-full max-w-md items-start gap-3 rounded-2xl border border-subtle bg-overlay px-4 py-3 text-sm text-default shadow-2xl animate-rise"
        :data-kind="item.kind"
      >
        <component :is="ICONS[item.kind]" class="mt-0.5 size-4 shrink-0" :class="TONE[item.kind]" aria-hidden="true" />
        <p class="flex-1 leading-6">{{ item.message }}</p>
        <button
          type="button"
          class="grid size-7 shrink-0 place-items-center rounded-md text-secondary hover:bg-hover"
          :aria-label="t('ui.toast.dismiss')"
          @click="dismissToast(item.id)"
        >
          <X class="size-4" aria-hidden="true" />
        </button>
      </div>
    </div>
  </div>
</template>

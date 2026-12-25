<script setup lang="ts">
import { X } from '@lucide/vue'
import { computed, onBeforeUnmount, ref, toRef, useId, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useFocusTrap } from '../composables/focus-trap.ts'
import HkButton from './HkButton.vue'

/**
 * پنجرهٔ modal (Modal از ONE CAFE: Teleport، bottom-sheet روی موبایل، اسلات footer) با افزوده‌های ۰۱ §۵-۲۳-۱۰:
 * `role="dialog"`، `aria-modal`، `aria-labelledby`، تلهٔ فوکوس و برگرداندن فوکوس، بستن با Esc؛ بی صدا و بی morph.
 *
 * فرمی که کاربر در آن چیزی نوشته با Esc، ضربدر یا کلیک بیرون بی‌پرسش پاک نمی‌شود. دکمهٔ «انصراف» خود فرم پاسخ همین پرسش است و
 * نمی‌پرسد.
 */
const open = defineModel<boolean>('open', { required: true })
const props = withDefaults(
  defineProps<{
    title: string
    description?: string
    size?: 'sm' | 'md' | 'lg'
    closeOnScrim?: boolean
    persistent?: boolean
  }>(),
  {
    size: 'md',
    closeOnScrim: true,
    persistent: false, // پنجره‌ای که فقط با کار خودش بسته می‌شود (ورود دوباره)
  },
)

const { t } = useI18n()
const id = useId()
const panel = ref<HTMLElement | null>(null)
/** فوکوس نخست روی اولین فیلد فرم است؛ پنجرهٔ بی‌فرم از دکمهٔ بستن آغاز می‌شود. */
const body = ref<HTMLElement | null>(null)
const firstField = computed(
  () => body.value?.querySelector<HTMLElement>('input:not([disabled]), select:not([disabled]), textarea') ?? null,
)
const { isTopmost } = useFocusTrap(panel, toRef(open), firstField)

/** ورودی کاربر از هر فیلدی که درون پنجره است حباب می‌شود */
const touched = ref(false)
const asking = ref(false)
const close = () => {
  if (touched.value) asking.value = true
  else open.value = false
}
const discard = () => {
  asking.value = false
  open.value = false
}
const onKeydown = (event: KeyboardEvent) => {
  if (event.key === 'Escape' && !event.defaultPrevented && isTopmost() && !props.persistent) {
    event.stopImmediatePropagation() // پنجرهٔ زیرین هم به همین document گوش می‌دهد
    close()
  }
}
watch(
  open,
  (value) => {
    touched.value = false
    asking.value = false
    if (value) document.addEventListener('keydown', onKeydown)
    else document.removeEventListener('keydown', onKeydown)
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKeydown)
})

const WIDTH = { sm: 'sm:max-w-sm', md: 'sm:max-w-lg', lg: 'sm:max-w-2xl' } as const
const onScrim = () => {
  if (props.closeOnScrim && !props.persistent) close()
}
</script>

<template>
  <!-- هر پنجره هنگام باز شدن به پایان body می‌رود، پس پنجره‌ای که دیرتر باز شده روی بقیه است -->
  <Teleport v-if="open" to="body">
    <div class="fixed inset-0 z-50 flex items-end justify-center bg-scrim sm:items-center sm:p-6" @click.self="onScrim">
      <div
        ref="panel"
        role="dialog"
        aria-modal="true"
        :aria-labelledby="`${id}-title`"
        :aria-describedby="description ? `${id}-desc` : undefined"
        tabindex="-1"
        class="card flex max-h-[92vh] w-full flex-col overflow-hidden bg-overlay animate-pop"
        :class="WIDTH[size]"
      >
        <div class="flex items-center justify-between gap-3 border-b border-subtle px-6 py-4">
          <h2 :id="`${id}-title`" class="text-base font-bold text-strong">{{ title }}</h2>
          <button
            v-if="!persistent"
            type="button"
            class="grid size-9 place-items-center rounded-lg text-secondary hover:bg-hover"
            :aria-label="t('ui.modal.close')"
            @click="close"
          >
            <X class="size-5" aria-hidden="true" />
          </button>
        </div>
        <p v-if="description" :id="`${id}-desc`" class="px-6 pt-4 text-sm text-secondary">{{ description }}</p>
        <div ref="body" class="overflow-y-auto p-6" @input="touched = true" @change="touched = true">
          <slot />
        </div>
        <div v-if="$slots.footer" class="flex items-center justify-end gap-2 border-t border-subtle px-6 py-4">
          <slot name="footer" />
        </div>
      </div>
    </div>
    <HkModal v-if="asking" open size="sm" :title="t('ui.modal.discardTitle')" @update:open="asking = false">
      <div class="flex justify-end gap-2">
        <HkButton variant="ghost" @click="asking = false">{{ t('ui.modal.keep') }}</HkButton>
        <HkButton variant="danger" @click="discard">{{ t('ui.modal.discard') }}</HkButton>
      </div>
    </HkModal>
  </Teleport>
</template>

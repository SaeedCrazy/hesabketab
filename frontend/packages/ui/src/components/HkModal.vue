<script setup lang="ts">
import { X } from '@lucide/vue'
import { onBeforeUnmount, ref, toRef, useId, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useFocusTrap } from '../composables/focus-trap.ts'

/**
 * پنجرهٔ modal (Modal از ONE CAFE: Teleport، bottom-sheet روی موبایل، اسلات footer) با افزوده‌های ۰۱ §۵-۲۳-۱۰:
 * `role="dialog"`، `aria-modal`، `aria-labelledby`، تلهٔ فوکوس و برگرداندن فوکوس، بستن با Esc؛ بی صدا و بی morph.
 */
const open = defineModel<boolean>('open', { required: true })
const props = withDefaults(
  defineProps<{ title: string; description?: string; size?: 'sm' | 'md' | 'lg'; closeOnScrim?: boolean }>(),
  {
    size: 'md',
    closeOnScrim: true,
  },
)

const { t } = useI18n()
const id = useId()
const panel = ref<HTMLElement | null>(null)
useFocusTrap(panel, toRef(open))

const close = () => {
  open.value = false
}
const onKeydown = (event: KeyboardEvent) => {
  if (event.key === 'Escape' && open.value) {
    event.stopPropagation()
    close()
  }
}
watch(
  open,
  (value) => {
    document.body.classList.toggle('overflow-hidden', value)
    if (value) document.addEventListener('keydown', onKeydown)
    else document.removeEventListener('keydown', onKeydown)
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  document.body.classList.remove('overflow-hidden')
  document.removeEventListener('keydown', onKeydown)
})

const WIDTH = { sm: 'sm:max-w-sm', md: 'sm:max-w-lg', lg: 'sm:max-w-2xl' } as const
const onScrim = () => {
  if (props.closeOnScrim) close()
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-50 flex items-end justify-center bg-scrim sm:items-center sm:p-6"
      @click.self="onScrim"
    >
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
        <header class="flex items-center justify-between gap-3 border-b border-subtle px-6 py-4">
          <h2 :id="`${id}-title`" class="text-base font-bold text-strong">{{ title }}</h2>
          <button
            type="button"
            class="grid size-9 place-items-center rounded-lg text-secondary hover:bg-hover"
            :aria-label="t('ui.modal.close')"
            @click="close"
          >
            <X class="size-5" aria-hidden="true" />
          </button>
        </header>
        <p v-if="description" :id="`${id}-desc`" class="px-6 pt-4 text-sm text-secondary">{{ description }}</p>
        <div class="overflow-y-auto p-6">
          <slot />
        </div>
        <footer v-if="$slots.footer" class="flex items-center justify-end gap-2 border-t border-subtle px-6 py-4">
          <slot name="footer" />
        </footer>
      </div>
    </div>
  </Teleport>
</template>

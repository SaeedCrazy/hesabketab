<script setup lang="ts">
import { HkInput } from '@hk/ui'
import { Eye, EyeOff, TriangleAlert } from '@lucide/vue'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'

defineOptions({ inheritAttrs: false })

/** رمز عبور با دکمهٔ دیدن و هشدار Caps Lock */
const model = defineModel<string>({ default: '' })
defineProps<{ autocomplete: 'current-password' | 'new-password' }>()

const { t } = useI18n()
const shown = ref(false)
const capsLock = ref(false)
function look(event: KeyboardEvent): void {
  capsLock.value = event.getModifierState('CapsLock')
}
</script>

<template>
  <div class="relative">
    <HkInput
      v-bind="$attrs"
      v-model="model"
      size="lg"
      dir="ltr"
      class="pe-12"
      :type="shown ? 'text' : 'password'"
      :autocomplete="autocomplete"
      autocapitalize="off"
      spellcheck="false"
      @keydown="look"
      @keyup="look"
    />
    <button
      type="button"
      class="absolute inset-y-0 start-1 my-auto grid size-10 place-items-center rounded-lg text-secondary hover:bg-hover"
      :aria-label="shown ? t('ui.password.hide') : t('ui.password.show')"
      :aria-pressed="shown"
      @click="shown = !shown"
    >
      <component :is="shown ? EyeOff : Eye" class="size-4" aria-hidden="true" />
    </button>
  </div>
  <p v-if="capsLock" class="flex items-center gap-2 text-xs text-warning" role="status">
    <TriangleAlert class="size-4" aria-hidden="true" />{{ t('auth.login.capsLock') }}
  </p>
</template>

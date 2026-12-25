<script setup lang="ts">
import { HkFormField } from '@hk/ui'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import PasswordInput from '../../components/PasswordInput.vue'

/** رمز تازه با تکرار آن؛ تا دو نوشته یکی نشده مقدار خالی است. طول لازم را سرور می‌داند و با خطای خودش می‌گوید. */
const model = defineModel<string>({ required: true })
defineProps<{ error?: string | null }>()

const { t } = useI18n()
const first = ref('')
const second = ref('')
const differs = computed(() => second.value !== '' && first.value !== second.value)

watch([first, second], () => {
  model.value = first.value === second.value ? first.value : ''
})
</script>

<template>
  <HkFormField :label="t('auth.password.new')" :hint="t('auth.password.newHint')" :error="error" required>
    <PasswordInput v-model="first" name="new-password" autocomplete="new-password" />
  </HkFormField>
  <HkFormField :label="t('auth.password.repeat')" :error="differs ? t('auth.password.differs') : null" required>
    <PasswordInput v-model="second" name="repeat-password" autocomplete="new-password" />
  </HkFormField>
</template>

<script setup lang="ts">
import { HkButton } from '@hk/ui'
import { useI18n } from 'vue-i18n'
import { useFormat } from '../../composables/format.ts'

defineProps<{ wait: number; loading: boolean }>()
const emit = defineEmits<{ send: [] }>()
const { t } = useI18n()
const { digits } = useFormat()
</script>

<template>
  <HkButton variant="ghost" :disabled="wait > 0" :loading="loading" @click="emit('send')">
    {{ wait > 0 ? t('auth.code.wait', { seconds: digits(wait) }) : t('auth.code.resend') }}
  </HkButton>
</template>

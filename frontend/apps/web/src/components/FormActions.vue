<script setup lang="ts">
import { useSession } from '@hk/auth'
import { HkButton } from '@hk/ui'
import { useI18n } from 'vue-i18n'

/** پایان هر فرم: دکمهٔ ذخیره (در کسب‌وکار فقط‌خواندنی خاموش) و پیام سرور کند */
defineProps<{ label: string; pending: boolean; slow?: boolean; disabled?: boolean; cancel?: boolean }>()
const emit = defineEmits<{ cancel: [] }>()
const session = useSession()
const { t } = useI18n()
</script>

<template>
  <div class="flex flex-wrap items-center gap-3">
    <HkButton type="submit" :loading="pending" :disabled="disabled || session.readOnly">{{ label }}</HkButton>
    <HkButton v-if="cancel" variant="ghost" @click="emit('cancel')">{{ t('common.actions.cancel') }}</HkButton>
    <p class="text-xs text-muted" role="status">{{ slow ? t('common.slow') : '' }}</p>
  </div>
</template>

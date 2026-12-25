<script setup lang="ts">
import { useSession, type AccessScope } from '@hk/auth'
import { HkButton } from '@hk/ui'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

defineOptions({ inheritAttrs: false })

/**
 * دکمهٔ کاری که چیزی را عوض می‌کند. کسی که مجوز ندارد آن را نمی‌بیند و در کسب‌وکار فقط‌خواندنی خاموش است، مگر آنکه
 * سرور همان کار را در آن حالت هم بپذیرد (`reads`). پنهان بودن دکمه محافظ نیست؛ سرور هر درخواست را خودش می‌سنجد (INV-AUTHZ-04).
 */
const props = defineProps<{
  permission?: string
  scope?: AccessScope
  variant?: 'primary' | 'ghost' | 'danger'
  type?: 'button' | 'submit'
  loading?: boolean
  disabled?: boolean
  iconOnly?: boolean
  label?: string
  /** سرور این کار را در کسب‌وکار فقط‌خواندنی هم می‌پذیرد: دیدن تاریخچه، بیرون بردن داده‌ها */
  reads?: boolean
}>()

const session = useSession()
const { t } = useI18n()
const off = computed(() => session.readOnly && !props.reads)
const allowed = computed(() => props.permission === undefined || session.access.can(props.permission, props.scope))
</script>

<template>
  <HkButton
    v-if="allowed"
    v-bind="$attrs"
    :variant="variant ?? 'primary'"
    :type="type ?? 'button'"
    :loading="loading"
    :disabled="disabled || off"
    :icon-only="iconOnly"
    :label="label"
    :title="off ? t('shell.readOnly.title') : iconOnly ? label : undefined"
  >
    <slot />
  </HkButton>
</template>

<script setup lang="ts">
import { useSession } from '@hk/auth'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'

/** پیوندهای صفحه‌های یک بخش که در منوی کنار جای جدا ندارند. صفحه‌ای که کاربر مجوزش را ندارد نمی‌آید. */
const props = defineProps<{ label: string; names: readonly string[] }>()
const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const session = useSession()

const tabs = computed(() =>
  props.names
    .map((name) => router.resolve({ name }))
    .filter(({ meta }) => meta.permission === undefined || session.access.can(meta.permission))
    .map(({ name, path, meta }) => ({ name, path, label: t(meta.titleKey ?? '') })),
)
</script>

<template>
  <nav :aria-label="label" class="-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0">
    <ul class="flex gap-1 border-b border-subtle">
      <li v-for="tab in tabs" :key="tab.path">
        <RouterLink
          :to="tab.path"
          :aria-current="tab.name === route.name ? 'page' : undefined"
          class="block border-b-2 px-3 py-3 text-sm whitespace-nowrap"
          :class="
            tab.name === route.name
              ? 'border-brand font-medium text-strong'
              : 'border-transparent text-secondary hover:text-default'
          "
        >
          {{ tab.label }}
        </RouterLink>
      </li>
    </ul>
  </nav>
</template>

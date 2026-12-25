<script setup lang="ts">
import { useSession } from '@hk/auth'
import { HkButton, HkEmptyState } from '@hk/ui'
import { CloudOff } from '@lucide/vue'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { safeNext } from '../../router/guard.ts'

/** سرور پاسخ نداد؛ این «وارد نشده» نیست و کاربر به صفحهٔ ورود فرستاده نمی‌شود. */
const { t } = useI18n()
const session = useSession()
const route = useRoute()
const router = useRouter()
const trying = ref(false)

async function retry(): Promise<void> {
  trying.value = true
  await session.load().then(
    () => router.replace(safeNext(route.query.next)),
    () => undefined, // هنوز پاسخی نیست؛ همین صفحه می‌ماند
  )
  trying.value = false
}
</script>

<template>
  <main class="grid min-h-screen place-items-center bg-base px-6">
    <div class="card w-full max-w-md">
      <h1 class="sr-only">{{ t('shell.unreachable.title') }}</h1>
      <HkEmptyState :icon="CloudOff" :title="t('shell.unreachable.title')" :text="t('shell.unreachable.text')">
        <HkButton class="mt-2" :loading="trying" @click="retry">{{ t('common.actions.retry') }}</HkButton>
      </HkEmptyState>
    </div>
  </main>
</template>

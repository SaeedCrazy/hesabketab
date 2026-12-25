<script setup lang="ts">
import type { Uuid } from '@hk/api-client'
import { useApi, useSession } from '@hk/auth'
import { HkBadge, HkButton, HkEmptyState } from '@hk/ui'
import { Store } from '@lucide/vue'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import QueryState from '../../components/QueryState.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { at, usePages } from '../../app/queries.ts'
import { useSubmit } from '../../composables/submit.ts'
import { useTextOr } from '../../composables/maybe-text.ts'
import AuthFrame from './AuthFrame.vue'
import { handoffUrl } from './handoff.ts'
import { useSignOut } from './sign-out.ts'

/** کسب‌وکارهای این حساب. هر کدام نشانی و کوکی خودش را دارد؛ رفتن به دیگری با توکن تحویل یک‌بارمصرف است. */
const { t } = useI18n()
const textOr = useTextOr()
const api = useApi()
const session = useSession()
const signOut = useSignOut()
const opening = ref<string | null>(null)

const list = usePages({
  key: ['me.tenants'],
  read: async (cursor, signal) =>
    (await api.GET('/api/v1/me/tenants', { params: { query: { limit: 50, ...at(cursor) } }, signal })).data,
})

const open = useSubmit(
  async (_key: string, id: Uuid) => {
    opening.value = id
    return (await api.POST('/api/v1/auth/switch-tenant', { body: { tenant_id: id } })).data
  },
  (target) => {
    if (target.host !== null && target.handoff_token) location.assign(handoffUrl(target.host, target.handoff_token))
    else location.assign('/')
  },
)
const statusOf = (status: string): string => textOr(`auth.businesses.status.${status}`, status)
</script>

<template>
  <AuthFrame
    :title="t('auth.businesses.title')"
    :text="session.status === 'outsider' ? t('auth.businesses.outsider') : t('auth.businesses.text')"
  >
    <QueryState :query="list">
      <HkEmptyState
        v-if="list.rows.value.length === 0"
        :icon="Store"
        :title="t('auth.businesses.empty')"
        :text="t('auth.businesses.emptyText')"
      />
      <ul v-else class="flex flex-col gap-3">
        <li v-for="tenant in list.rows.value" :key="tenant.id" class="card flex items-center gap-3 p-4">
          <div class="min-w-0 flex-1">
            <p class="truncate font-bold text-strong" dir="auto">{{ tenant.display_name }}</p>
            <p v-if="tenant.host" class="truncate text-start text-xs text-muted">
              <bdi dir="ltr">{{ tenant.host }}</bdi>
            </p>
            <HkBadge v-if="tenant.status !== 'active'" tone="warning" class="mt-1">
              {{ statusOf(tenant.status) }}
            </HkBadge>
          </div>
          <RouterLink v-if="tenant.id === session.tenant?.id" to="/" class="btn-ghost">
            {{ t('auth.businesses.here') }}
          </RouterLink>
          <HkButton
            v-else
            :disabled="tenant.host === null"
            :loading="open.pending.value && opening === tenant.id"
            :aria-label="t('auth.businesses.openNamed', { name: tenant.display_name })"
            @click="open.submit(tenant.id)"
          >
            {{ t('auth.businesses.open') }}
          </HkButton>
        </li>
      </ul>
      <HkButton v-if="list.hasMore.value" variant="ghost" :loading="list.loadingMore.value" @click="list.more()">
        {{ t('ui.table.more') }}
      </HkButton>
    </QueryState>
    <ProblemNotice v-if="open.problem.value" :problem="open.problem.value" />
    <HkButton variant="ghost" @click="signOut()">{{ t('shell.user.logout') }}</HkButton>
  </AuthFrame>
</template>

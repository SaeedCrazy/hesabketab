<script setup lang="ts">
import { useApi, useSession, type Me } from '@hk/auth'
import { HkButton, HkCard, HkFormField, HkInput, HkSegmented, HkSelect, toast } from '@hk/ui'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { etag } from '../../app/queries.ts'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useDraft } from '../../composables/draft.ts'
import { useProblemToast } from '../../composables/problems.ts'
import { useFormat } from '../../composables/format.ts'
import { useSubmit } from '../../composables/submit.ts'
import { usePrefsStore } from '../../stores/prefs.ts'
import ProfileTabs from './ProfileTabs.vue'

const { t } = useI18n()
const { digits } = useFormat()
const api = useApi()
const session = useSession()
const prefs = usePrefsStore()
const complain = useProblemToast()

const { base, form, dirty, take } = useDraft<Me, { name: string; locale: 'fa-IR' | 'en-US' }>(
  () => session.me ?? undefined,
  { name: '', locale: 'fa-IR' },
  (me) => ({ name: me.display_name, locale: me.locale }),
)
const locales = [
  { value: 'fa-IR' as const, label: 'فارسی' },
  { value: 'en-US' as const, label: 'English' },
]
const units = computed(() => [
  { value: 'IRR' as const, label: t('common.units.IRR') },
  { value: 'IRT' as const, label: t('common.units.IRT') },
])

const save = useSubmit(
  async () => {
    if (base.value === undefined) throw new Error('no account')
    const { data } = await api.PATCH('/api/v1/me', {
      params: { header: { 'If-Match': etag(base.value) } },
      body: { display_name: form.value.name, locale: form.value.locale },
    })
    return data
  },
  (me) => {
    session.update(me)
    take(me)
    toast(t('common.saved'), 'success')
  },
)

/** کسی در زبانهٔ دیگر همین‌ها را عوض کرده است: مقدار تازه خوانده می‌شود */
async function reload(): Promise<void> {
  try {
    await session.load()
    if (session.me !== null) take(session.me)
    save.reset()
  } catch (error) {
    complain(error)
  }
}
</script>

<template>
  <div class="flex max-w-2xl flex-col gap-6">
    <ProfileTabs />
    <HkCard :title="t('profile.me.card')" :subtitle="t('profile.me.cardText')">
      <form class="flex flex-col gap-5" novalidate @submit.prevent="dirty && form.name.trim() !== '' && save.submit()">
        <HkFormField
          :label="t('profile.me.name')"
          :error="form.name.trim() === '' ? t('common.required') : save.errorAt('/display_name')"
          required
        >
          <HkInput v-model="form.name" dir="auto" autocomplete="name" maxlength="200" />
        </HkFormField>
        <HkFormField :label="t('profile.me.language')">
          <HkSelect v-model="form.locale" :options="locales" />
        </HkFormField>
        <dl class="grid gap-3 text-sm sm:grid-cols-2">
          <div v-if="session.me?.phone">
            <dt class="text-xs text-muted">{{ t('profile.me.phone') }}</dt>
            <dd class="text-default">
              <bdi dir="ltr" class="num">{{ digits(session.me.phone ?? '') }}</bdi>
            </dd>
          </div>
          <div v-if="session.me?.email">
            <dt class="text-xs text-muted">{{ t('profile.me.email') }}</dt>
            <dd class="break-all text-default">
              <bdi dir="ltr">{{ session.me.email }}</bdi>
            </dd>
          </div>
        </dl>
        <ProblemNotice
          v-if="save.problem.value"
          :problem="save.problem.value"
          :pointers="['/display_name']"
          @retry="reload"
        />
        <!-- نام و زبان از آنِ خود کاربر است و در کسب‌وکار فقط‌خواندنی هم عوض می‌شود -->
        <div class="flex items-center gap-3">
          <HkButton type="submit" :disabled="!dirty" :loading="save.pending.value">{{
            t('common.actions.save')
          }}</HkButton>
        </div>
      </form>
    </HkCard>
    <HkCard :title="t('profile.display.title')" :subtitle="t('profile.display.text')">
      <HkSegmented v-model="prefs.displayUnit" :options="units" :label="t('profile.display.unit')" />
    </HkCard>
    <HkCard :title="t('profile.business.title')" :subtitle="t('profile.business.text')">
      <RouterLink to="/businesses" class="btn-ghost">{{ t('profile.business.open') }}</RouterLink>
    </HkCard>
  </div>
</template>

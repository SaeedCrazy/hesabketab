<script setup lang="ts">
import { useApi } from '@hk/auth'
import { HkAlert, HkButton, HkCheckbox, HkFormField, HkInput, HkModal } from '@hk/ui'
import { useQuery } from '@tanstack/vue-query'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { REFERENCE } from '../../app/queries.ts'
import FormActions from '../../components/FormActions.vue'
import ProblemNotice from '../../components/ProblemNotice.vue'
import { useNames } from '../../composables/names.ts'
import { useSubmit } from '../../composables/submit.ts'
import ConflictNotice from './ConflictNotice.vue'
import { allRoles, type Conflict, type Member, type RoleSummary } from './members.ts'

/**
 * دعوت با شمارهٔ موبایل. نقش «عضو ساده» از پیش انتخاب شده است، چون عضوی که هیچ نقشی ندارد اعلان هم نمی‌گیرد. نقش مالک از این‌جا
 * داده نمی‌شود.
 */
const open = defineModel<boolean>('open', { required: true })
const props = defineProps<{ again?: Member | null }>()
const emit = defineEmits<{ invited: [] }>()

const { t } = useI18n()
const api = useApi()
const names = useNames()

const name = ref('')
const phone = ref('')
const chosen = ref<Record<string, boolean>>({})
const tried = ref(false)
const sent = ref<{ readonly name: string; readonly conflicts: readonly Conflict[] } | null>(null)

const roles = useQuery({
  queryKey: ['core.roles', 'all'],
  queryFn: ({ signal }) => allRoles(api, signal),
  staleTime: REFERENCE,
  enabled: open,
})
const offered = computed(() => (roles.data.value ?? []).filter((role) => role.is_active && !role.grants_all))
const roleIds = computed(() => offered.value.filter((role) => chosen.value[role.id] === true).map((role) => role.id))

function start(): void {
  sent.value = null
  tried.value = false
  name.value = props.again?.display_name ?? ''
  phone.value = props.again?.contact_masked === false ? (props.again.phone ?? '') : ''
  chosen.value = props.again == null ? usual(offered.value) : {}
}
const usual = (list: readonly RoleSummary[]): Record<string, boolean> =>
  Object.fromEntries(list.map((role) => [role.id, role.is_system && role.code === 'member']))

const invite = useSubmit(
  async (key: string) =>
    (
      await api.POST('/api/v1/core/members/invitations', {
        params: { header: { 'Idempotency-Key': key } },
        body: { channel: 'sms', display_name: name.value, phone: phone.value, role_ids: roleIds.value },
      })
    ).data,
  (result) => {
    sent.value = { name: name.value, conflicts: result.warnings }
    emit('invited')
  },
)
watch(open, (now) => {
  invite.reset()
  if (now) start()
})
watch(offered, (list) => {
  if (props.again == null) chosen.value = { ...usual(list), ...chosen.value } // خواندن دوبارهٔ نقش‌ها انتخاب کاربر را پاک نمی‌کند
})
/** دعوت دوباره جای دعوت پیشین را می‌گیرد و API نقش‌های آن را نمی‌گوید؛ پس بی صدا «عضو ساده» فرستاده نمی‌شود */
const noRole = computed(() => props.again != null && roleIds.value.length === 0)

function submit(): void {
  tried.value = true
  if (name.value.trim() !== '' && phone.value.trim() !== '' && !noRole.value) void invite.submit()
}
const need = (value: string): string | null => (tried.value && value.trim() === '' ? t('common.required') : null)
</script>

<template>
  <HkModal v-model:open="open" :title="t('settings.invite.title')" :close-on-scrim="false">
    <div v-if="sent" class="flex flex-col gap-4">
      <HkAlert tone="success">{{ t('settings.invite.sent', { name: sent.name }) }}</HkAlert>
      <ConflictNotice :conflicts="sent.conflicts" />
      <HkButton class="self-start" @click="open = false">{{ t('common.actions.close') }}</HkButton>
    </div>
    <form v-else class="flex flex-col gap-5" novalidate @submit.prevent="submit">
      <p class="text-sm leading-7 text-secondary">{{ t('settings.invite.text') }}</p>
      <HkFormField :label="t('settings.invite.name')" :error="need(name) ?? invite.errorAt('/display_name')" required>
        <HkInput v-model="name" dir="auto" autocomplete="off" maxlength="200" />
      </HkFormField>
      <HkFormField :label="t('settings.invite.phone')" :error="need(phone) ?? invite.errorAt('/phone')" required>
        <HkInput v-model="phone" dir="ltr" inputmode="tel" autocomplete="off" maxlength="40" />
      </HkFormField>
      <HkAlert v-if="again" tone="warning" :live="false">{{ t('settings.invite.againText') }}</HkAlert>
      <fieldset :aria-describedby="tried && noRole ? 'invite-roles-error' : undefined">
        <legend class="text-sm font-medium text-secondary">{{ t('settings.invite.roles') }}</legend>
        <HkCheckbox
          v-for="role in offered"
          :key="role.id"
          v-model="chosen[role.id]"
          :label="names.role(role)"
          :hint="names.roleText(role)"
        />
        <p v-if="tried && noRole" id="invite-roles-error" role="alert" class="mt-2 text-xs text-danger">
          {{ t('settings.invite.chooseRole') }}
        </p>
      </fieldset>
      <ProblemNotice
        v-if="roles.error.value"
        :problem="roles.error.value"
        :retry="t('common.actions.retry')"
        @retry="roles.refetch()"
      />
      <ProblemNotice
        v-if="invite.problem.value"
        :problem="invite.problem.value"
        :pointers="['/display_name', '/phone']"
      />
      <FormActions
        :label="t('settings.invite.send')"
        :pending="invite.pending.value"
        :slow="invite.slow.value"
        cancel
        @cancel="open = false"
      />
    </form>
  </HkModal>
</template>

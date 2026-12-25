import { computed, toValue, type ComputedRef, type MaybeRefOrGetter } from 'vue'
import type { AccessScope } from './access.ts'
import { useSession } from './session.ts'

/** آیا کاربر این کار را می‌تواند؟ فقط برای نشان دادن یا ندادن؛ سرور هر درخواست را خودش می‌سنجد. */
export function useCan(permission: string, scope?: MaybeRefOrGetter<AccessScope | undefined>): ComputedRef<boolean> {
  const session = useSession()
  return computed(() => session.access.can(permission, toValue(scope)))
}

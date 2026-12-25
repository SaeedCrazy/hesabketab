import type { Uuid } from '@hk/api-client'
import { useRoute } from 'vue-router'

/** شکل شناسه در نشانی صفحه‌ها؛ نشانی دیگر صفحهٔ «پیدا نشد» است و هیچ درخواستی نمی‌فرستد. */
export const ID = ':id([0-9a-f-]{36})'

export function useRouteId(): Uuid {
  return String(useRoute().params['id']) as Uuid
}

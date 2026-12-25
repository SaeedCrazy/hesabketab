import { useSession } from '@hk/auth'
import { useProblemToast } from '../../composables/problems.ts'

/**
 * خروج با بار شدن دوبارهٔ صفحه، تا هیچ داده‌ای از کاربر پیشین در حافظه نماند. `then` جایی است که پس از خروج باز می‌شود. نتیجهٔ `false`
 * یعنی خروج انجام نشد و کاربر پیامش را دیده است.
 */
export function useSignOut(): (everywhere?: boolean, then?: () => void) => Promise<boolean> {
  const session = useSession()
  const complain = useProblemToast()
  return async (everywhere = false, then = () => location.assign('/login')) => {
    try {
      await session.signOut(everywhere)
      then()
      return true
    } catch (error) {
      complain(error)
      return false
    }
  }
}

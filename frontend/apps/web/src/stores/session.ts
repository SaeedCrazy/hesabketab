import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

/**
 * نشست (فقط وضعیت کلاینت؛ ۰۱ §۵-۲۳-۳). فاز ۰ backend ندارد: `signInStub` فقط در حافظه نشست می‌سازد و هیچ
 * توکن یا رمزی در storage نمی‌ماند. فاز ۱ آن را با کوکی نشست `__Host-` و `/api/v1/auth` جایگزین می‌کند.
 */
export const useSessionStore = defineStore('session', () => {
  const user = ref<{ username: string } | null>(null)
  const isSignedIn = computed(() => user.value !== null)

  async function signInStub(username: string, password: string): Promise<boolean> {
    await new Promise((resolve) => setTimeout(resolve, 150))
    if (username.trim() === '' || password === '') return false
    user.value = { username: username.trim() }
    return true
  }

  function signOut(): void {
    user.value = null
  }

  return { user, isSignedIn, signInStub, signOut }
})

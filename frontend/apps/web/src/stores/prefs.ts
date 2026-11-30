import { applyTheme, isTheme, preferredTheme, type Theme } from '@hk/ui'
import { defineStore } from 'pinia'
import { ref, watch } from 'vue'

/** ترجیحات کاربر (تم، واحد نمایش مبلغ و نوع رقم؛ ۰۱ §۵-۲۳-۳). فقط ترجیح نمایشی در localStorage می‌ماند. */
const KEY = 'hk.prefs.v1'

interface StoredPrefs {
  theme?: Theme
  displayUnit?: 'IRR' | 'IRT'
}

function load(): StoredPrefs {
  try {
    const raw = localStorage.getItem(KEY)
    const parsed: unknown = raw ? JSON.parse(raw) : {}
    if (typeof parsed !== 'object' || parsed === null) return {}
    const p = parsed as Record<string, unknown>
    return {
      ...(isTheme(p.theme) ? { theme: p.theme } : {}),
      ...(p.displayUnit === 'IRR' || p.displayUnit === 'IRT' ? { displayUnit: p.displayUnit } : {}),
    }
  } catch {
    return {}
  }
}

export const usePrefsStore = defineStore('prefs', () => {
  const stored = load()
  const theme = ref<Theme>(stored.theme ?? preferredTheme())
  const displayUnit = ref<'IRR' | 'IRT'>(stored.displayUnit ?? 'IRR')
  const digits = ref<'fa' | 'latin'>('fa')

  watch(
    [theme, displayUnit],
    () => {
      applyTheme(theme.value)
      try {
        localStorage.setItem(KEY, JSON.stringify({ theme: theme.value, displayUnit: displayUnit.value }))
      } catch {
        // حالت خصوصی مرورگر: ترجیح فقط تا پایان نشست می‌ماند
      }
    },
    { immediate: true },
  )

  function toggleTheme(): void {
    theme.value = theme.value === 'light' ? 'dark' : 'light'
  }

  return { theme, displayUnit, digits, toggleTheme }
})

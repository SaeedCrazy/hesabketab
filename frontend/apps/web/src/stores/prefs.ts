import { applyTheme, isTheme, preferredTheme, type Theme } from '@hk/ui'
import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'

/**
 * ترجیحات نمایشی کاربر (تم و واحد مبلغ؛ ۰۱ §۵-۲۳-۳) که در localStorage می‌ماند. تا کاربر چیزی انتخاب نکرده است واحد مبلغ همان
 * تنظیم کسب‌وکار است (`businessUnit`).
 */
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
  const chosenUnit = ref<'IRR' | 'IRT' | undefined>(stored.displayUnit)
  const businessUnit = ref<'IRR' | 'IRT'>('IRR')
  const displayUnit = computed({
    get: () => chosenUnit.value ?? businessUnit.value,
    set: (unit) => (chosenUnit.value = unit),
  })

  watch(
    [theme, chosenUnit],
    () => {
      applyTheme(theme.value)
      try {
        localStorage.setItem(KEY, JSON.stringify({ theme: theme.value, displayUnit: chosenUnit.value }))
      } catch {
        // حالت خصوصی مرورگر: ترجیح فقط تا پایان نشست می‌ماند
      }
    },
    { immediate: true },
  )

  function toggleTheme(): void {
    theme.value = theme.value === 'light' ? 'dark' : 'light'
  }

  return { theme, displayUnit, businessUnit, toggleTheme }
})

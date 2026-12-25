import { useI18n } from 'vue-i18n'

/** متن یک کلید که از سرور آمده است؛ اگر برنامه هنوز متنی برایش ندارد `fallback`، نه کلید خام i18n. */
export function useTextOr() {
  const i18n = useI18n()
  return <F>(key: string, fallback: F): string | F => (i18n.te(key) ? i18n.t(key) : fallback)
}

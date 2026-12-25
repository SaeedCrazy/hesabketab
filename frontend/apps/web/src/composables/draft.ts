import { computed, ref, shallowRef, watch, type ComputedRef, type Ref, type ShallowRef } from 'vue'

/** ردیف سرور با `row_version` شناخته می‌شود و چیزی که نسخه ندارد با خودش */
const versionOf = (row: unknown): unknown =>
  typeof row === 'object' && row !== null && 'row_version' in row ? row.row_version : row

export interface Draft<T, F extends object> {
  /** نسخه‌ای که فرم از رویش پر شده است؛ `If-Match` همیشه از این می‌آید */
  readonly base: Readonly<ShallowRef<T | undefined>>
  readonly form: Ref<F>
  readonly dirty: ComputedRef<boolean>
  /** فرم را از یک نسخه پر می‌کند */
  readonly take: (row: T) => void
  /**
   * نسخهٔ تازه‌ای که خود کاربر از فرم دیگر همین صفحه ساخته است؛ نوشته‌های این فرم می‌ماند. فقط وقتی که این فرم هم روی همان نسخهٔ
   * پیشین بوده؛ وگرنه تغییر کس دیگری در میان است و باید ۴۱۲ بگیرد.
   */
  readonly rebase: (row: T, previous: T | undefined) => void
}

/**
 * فرم ویرایش یک ردیف. خواندن دوبارهٔ پس‌زمینه (SSE یا برگشت به زبانه) نوشته‌های کاربر را پاک نمی‌کند: تا فرم دست‌نخورده است نسخهٔ
 * تازه را می‌گیرد و پس از آن روی نسخهٔ خودش می‌ماند، پس اگر کس دیگری ردیف را عوض کرده باشد سرور ۴۱۲ می‌دهد و کار او بی‌خبر
 * رونویسی نمی‌شود.
 */
export function useDraft<T, F extends object>(source: () => T | undefined, empty: F, fill: (row: T) => F): Draft<T, F> {
  const base = shallowRef<T>()
  const form = ref(empty) as Ref<F>
  const clean = ref(JSON.stringify(empty))
  const dirty = computed(() => JSON.stringify(form.value) !== clean.value)

  function take(row: T): void {
    const next = fill(row)
    base.value = row
    clean.value = JSON.stringify(next)
    form.value = next
  }
  watch(
    source,
    (row) => {
      if (row !== undefined && !dirty.value) take(row)
    },
    { immediate: true },
  )
  function rebase(row: T, previous: T | undefined): void {
    if (previous !== undefined && versionOf(base.value) === versionOf(previous)) base.value = row
  }
  return { base, form, dirty, take, rebase }
}

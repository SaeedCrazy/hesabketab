import { onScopeDispose, readonly, ref, watch, type Ref } from 'vue'

/** مقدار پس از آن‌که کاربر دست از تایپ کشید؛ برای جست‌وجویی که سرور انجام می‌دهد */
export function refDebounced<T>(source: Ref<T>, milliseconds: number): Readonly<Ref<T>> {
  const settled = ref(source.value) as Ref<T>
  let timer: ReturnType<typeof setTimeout> | undefined
  watch(source, (value) => {
    clearTimeout(timer)
    timer = setTimeout(() => (settled.value = value), milliseconds)
  })
  onScopeDispose(() => clearTimeout(timer))
  return readonly(settled) as Readonly<Ref<T>>
}

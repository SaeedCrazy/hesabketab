import { defineAsyncComponent, type Component } from 'vue'

/** پوستهٔ برنامه فقط پس از ورود لازم است، پس در فایل ورودی نیست */
export const shellLayout = () => import('./ShellLayout.vue')

/** جزئی که همیشه لازم است و دیرتر می‌آید؛ اگر شبکه همان لحظه قطع باشد تا وصل شدن دوباره خواسته می‌شود */
export const patiently = (load: () => Promise<Component>) =>
  defineAsyncComponent({
    loader: load,
    onError: (_error, retry, _fail, attempts) => void setTimeout(retry, Math.min(500 * 2 ** attempts, 15_000)),
  })

import { QueryClient, useInfiniteQuery, type QueryKey } from '@tanstack/vue-query'
import { computed, toValue, type ComputedRef, type MaybeRefOrGetter, type Ref } from 'vue'

/** ۰۱ §۵-۲۳-۳: دادهٔ سرور ۳۰ ثانیه تازه است و فهرست‌های پایه ۵ دقیقه؛ تکرار کار خود کلاینت API است. */
export const REFERENCE = 5 * 60_000

export function createQueries(): QueryClient {
  return new QueryClient({
    defaultOptions: { queries: { staleTime: 30_000, retry: false }, mutations: { retry: false } },
  })
}

interface PageOf<T> {
  readonly data: readonly T[]
  readonly page: { readonly next_cursor?: string | null }
}

/** آنچه `QueryState` از یک پرسش می‌خواهد؛ پاسخ `useQuery` و `usePages` هر دو همین‌اند */
export interface Loadable {
  /** undefined یعنی هنوز یک بار هم خوانده نشده است */
  readonly data: Readonly<Ref<unknown>>
  readonly isPending: Readonly<Ref<boolean>>
  readonly error: Readonly<Ref<unknown>>
  readonly refetch: () => unknown
  /** خطا از «نمایش بیشتر» است و ردیف‌های پیشین تازه‌اند */
  readonly moreFailed?: Readonly<Ref<boolean>>
  readonly more?: () => unknown
}

export interface Pages<T> extends Loadable {
  readonly rows: ComputedRef<readonly T[]>
  readonly hasMore: Readonly<Ref<boolean>>
  readonly loadingMore: Readonly<Ref<boolean>>
  readonly moreFailed: Readonly<Ref<boolean>>
  readonly more: () => void
  readonly refetch: () => void
}

/** فهرست با صفحه‌بندی مکان‌نما برای `HkDataTable`. کلید باید همهٔ فیلترها و شرکت را داشته باشد. */
export function usePages<T>(options: {
  key: MaybeRefOrGetter<QueryKey>
  read: (cursor: string | undefined, signal: AbortSignal) => Promise<PageOf<T>>
  enabled?: MaybeRefOrGetter<boolean>
}): Pages<T> {
  const query = useInfiniteQuery({
    queryKey: computed(() => toValue(options.key)),
    queryFn: ({ pageParam, signal }) => options.read(pageParam, signal),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last: PageOf<T>) => last.page.next_cursor ?? undefined,
    enabled: computed(() => toValue(options.enabled) ?? true),
  })
  return {
    data: query.data,
    rows: computed(() => query.data.value?.pages.flatMap((page) => page.data) ?? []),
    isPending: query.isPending,
    error: query.error,
    hasMore: query.hasNextPage,
    loadingMore: query.isFetchingNextPage,
    moreFailed: query.isFetchNextPageError,
    more: () => void query.fetchNextPage(),
    refetch: () => void query.refetch(),
  }
}

/** همهٔ صفحه‌های یک فهرست پایه که همیشه کوتاه است (نوع بُعد، کلید ثبت، نقش)، برای انتخاب از آن */
export async function readAll<T>(read: (page: { limit: number; cursor?: string }) => Promise<PageOf<T>>): Promise<T[]> {
  const rows: T[] = []
  let cursor: string | undefined
  do {
    const { data, page } = await read({ limit: 200, ...at(cursor) })
    rows.push(...data)
    cursor = page.next_cursor ?? undefined
  } while (cursor !== undefined)
  return rows
}

/** پارامتر `cursor` فقط وقتی صفحهٔ بعد خواسته شده است */
export function at(cursor: string | undefined): { cursor?: string } {
  return cursor === undefined ? {} : { cursor }
}

/** نسخهٔ ردیف برای `If-Match` (۰۱ §۵-۲۲-۳) */
export function etag(row: { readonly row_version: number }): string {
  return `"${String(row.row_version)}"`
}

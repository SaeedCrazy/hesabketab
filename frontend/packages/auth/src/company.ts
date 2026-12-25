import type { components } from '@hk/api-client'
import { defineStore } from 'pinia'
import { computed, ref, shallowRef } from 'vue'
import { useApi } from './api.ts'

export type Company = components['schemas']['MyCompany']
export type Branch = components['schemas']['MyBranch']

/** فقط شناسهٔ شرکت. هر زبانه شرکت خودش را دارد (sessionStorage) و زبانهٔ تازه با آخرین شرکت باز می‌شود (localStorage). */
const KEY = 'hk.company.v1'

function remembered(): string | null {
  try {
    return sessionStorage.getItem(KEY) ?? localStorage.getItem(KEY)
  } catch {
    return null
  }
}

function remember(id: string): void {
  try {
    sessionStorage.setItem(KEY, id)
    localStorage.setItem(KEY, id)
  } catch {
    // حالت خصوصی مرورگر: انتخاب فقط تا بستن صفحه می‌ماند
  }
}

interface Answer<T> {
  readonly data: { readonly data: readonly T[]; readonly page: { readonly next_cursor?: string | null } }
}

/** همهٔ صفحه‌ها، به ترتیب ساخته شدن (شناسه زمان‌مرتب است): دستگاهی که چیزی به یاد ندارد با شرکت اصلی باز می‌شود، نه تازه‌ترین */
async function everything<T extends { readonly id: string }>(
  read: (cursor: { cursor?: string }) => Promise<Answer<T>>,
): Promise<readonly T[]> {
  const rows: T[] = []
  let next: string | undefined
  do {
    const { data } = await read(next === undefined ? {} : { cursor: next })
    rows.push(...data.data)
    next = data.page.next_cursor ?? undefined
  } while (next !== undefined)
  return rows.sort((a, b) => (a.id < b.id ? -1 : 1))
}

/** شرکت‌هایی که کاربر به آن‌ها دسترسی دارد و شرکت جاری همین زبانه. */
export const useCompany = defineStore('company', () => {
  const api = useApi()
  const companies = shallowRef<readonly Company[]>([])
  const branches = shallowRef<readonly Branch[]>([])
  const id = ref<Company['id'] | null>(null)

  let loaded: Promise<void> | undefined

  const current = computed(() => companies.value.find((company) => company.id === id.value) ?? null)
  const ownBranches = computed(() => branches.value.filter((branch) => branch.company_id === id.value))

  async function load(): Promise<void> {
    const [found, places] = await Promise.all([
      everything((cursor) =>
        api.GET('/api/v1/me/companies', { params: { query: { is_active: true, limit: 200, ...cursor } } }),
      ),
      everything((cursor) =>
        api.GET('/api/v1/me/branches', { params: { query: { is_active: true, limit: 200, ...cursor } } }),
      ),
    ])
    companies.value = found
    branches.value = places
    const wanted = id.value ?? remembered()
    id.value = (companies.value.find((company) => company.id === wanted) ?? companies.value[0])?.id ?? null
  }

  /** فقط بار نخست می‌خواند؛ `load` پس از ساختن یا عوض کردن شرکت است. */
  function ready(): Promise<void> {
    loaded ??= load().catch((error: unknown) => {
      loaded = undefined
      throw error
    })
    return loaded
  }

  function select(next: Company['id']): void {
    if (!companies.value.some((company) => company.id === next)) return
    id.value = next
    remember(next)
  }

  return { companies, branches, id, current, ownBranches, ready, load, select }
})

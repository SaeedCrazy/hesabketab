import type { components } from '@hk/api-client'
import type { HkApi } from '@hk/auth'
import { at, readAll } from '../../app/queries.ts'

export type Member = components['schemas']['MemberOut']
export type RoleSummary = components['schemas']['RoleSummary']
export type Conflict = components['schemas']['SodConflictOut']

export const STATUS_TONE = { active: 'success', invited: 'brand', suspended: 'warning', removed: 'neutral' } as const

/** API مسیری برای یک عضو ندارد؛ فهرست تا پیدا شدنش خوانده می‌شود. */
export async function findMember(api: HkApi, id: string, signal: AbortSignal): Promise<Member | null> {
  let cursor: string | undefined
  do {
    const query = { limit: 200, ...at(cursor) }
    const { data } = await api.GET('/api/v1/core/members', { params: { query }, signal })
    const found = data.data.find((member) => member.id === id)
    if (found !== undefined) return found
    cursor = data.page.next_cursor ?? undefined
  } while (cursor !== undefined)
  return null
}

/** همهٔ نقش‌ها، هر چند صفحه که باشد */
export async function allRoles(api: HkApi, signal: AbortSignal): Promise<readonly RoleSummary[]> {
  return readAll(async (query) => (await api.GET('/api/v1/core/roles', { params: { query }, signal })).data)
}

/** همهٔ عضوهای فعال؛ اگر بیش از `most` نفر باشند null، بی خواندن بقیه */
export async function allMembers(
  api: HkApi,
  signal: AbortSignal,
  most = Number.POSITIVE_INFINITY,
): Promise<readonly Member[] | null> {
  const rows: Member[] = []
  let cursor: string | undefined
  do {
    const query = { status: 'active' as const, limit: Math.min(200, most), ...at(cursor) }
    const { data } = await api.GET('/api/v1/core/members', { params: { query }, signal })
    rows.push(...data.data)
    cursor = data.page.next_cursor ?? undefined
    if (cursor !== undefined && rows.length >= most) return null
  } while (cursor !== undefined)
  return rows
}

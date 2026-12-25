import type { components } from '@hk/api-client'

type AssignmentScopes = components['schemas']['AssignmentScopes']

/** null یعنی همهٔ کسب‌وکار؛ وگرنه هر عضو یک انتساب محدود است. */
export type Limits = readonly AssignmentScopes[] | null

/** جایی که کار در آن انجام می‌شود. شیء خالی یعنی خود کسب‌وکار، نه یک شرکت یا شعبه. */
export interface AccessScope {
  readonly company?: string | undefined
  readonly branch?: string | undefined
}

/**
 * مجوزهای کاربر جاری، با همان قاعدهٔ سرور (`ScopeFilter.allows`): پیش‌فرض منع است و انتساب محدود به یک شرکت، کاری را که شرکت
 * ندارد نمی‌پوشاند.
 */
export class Access {
  static readonly none = new Access([])
  readonly #limits: ReadonlyMap<string, Limits>

  constructor(permissions: Iterable<{ permission: string; limits: Limits }>) {
    this.#limits = new Map(Array.from(permissions, (item) => [item.permission, item.limits]))
  }

  /** بی `scope`: دست‌کم یک جا (برای منو و صفحه). با `scope`: درست همان‌جا (برای دکمه). */
  can(permission: string, scope?: AccessScope): boolean {
    const limits = this.#limits.get(permission)
    if (limits === undefined) return false
    if (limits === null || scope === undefined) return true
    return limits.some((limit) => covers(limit, scope))
  }
}

function covers(limit: AssignmentScopes, scope: AccessScope): boolean {
  const { company_ids: companies, branch_ids: branches, ...finer } = limit
  return (
    allows(companies, scope.company) &&
    allows(branches, scope.branch) &&
    Object.values(finer).every((ids) => ids.length === 0)
  )
}

function allows(ids: readonly string[] | undefined, id: string | undefined): boolean {
  if (ids === undefined || ids.length === 0) return true
  return id !== undefined && ids.includes(id)
}

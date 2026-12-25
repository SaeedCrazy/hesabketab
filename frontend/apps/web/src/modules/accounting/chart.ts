import type { components } from '@hk/api-client'
import type { HkApi } from '@hk/auth'
import { faSearchKey } from '@hk/text'

export type AccountNode = components['schemas']['AccountNode']
export type Account = components['schemas']['AccountOut']
export type Levels = components['schemas']['CoaLevelsOut']
export type CompanyId = AccountNode['id']

export interface Branch {
  readonly account: AccountNode
  readonly children: readonly Branch[]
}

export const chartKey = (company: string | undefined): readonly unknown[] => ['ledger.accounts', company]

export async function readTree(api: HkApi, id: CompanyId, signal: AbortSignal): Promise<readonly AccountNode[]> {
  const { data } = await api.GET('/api/v1/ledger/companies/{id}/accounts/tree', { params: { path: { id } }, signal })
  return data.accounts
}

/** درخت از فهرست صاف سرور؛ فرزندان هر حساب به ترتیب کد. حسابی که والدش در فهرست نیست گم نمی‌شود و بالا می‌آید. */
export function growTree(accounts: readonly AccountNode[]): readonly Branch[] {
  const known = new Set(accounts.map(({ id }) => id))
  const below = new Map<string | null, AccountNode[]>()
  for (const account of accounts) {
    const parent = account.parent_id !== null && known.has(account.parent_id) ? account.parent_id : null
    below.set(parent, [...(below.get(parent) ?? []), account])
  }
  const grow = (parent: string | null): readonly Branch[] =>
    (below.get(parent) ?? [])
      .sort((a, b) => a.code.localeCompare(b.code, 'en', { numeric: true }))
      .map((account) => ({ account, children: grow(account.id) }))
  return grow(null)
}

/** کلید جست‌وجوی هر حساب یک بار ساخته می‌شود، نه با هر حرف */
const keys = new WeakMap<AccountNode, string>()
function keyOf(account: AccountNode): string {
  const key = keys.get(account) ?? faSearchKey(`${account.code} ${account.name}`)
  keys.set(account, key)
  return key
}

/** فقط شاخه‌هایی که خودشان یا یکی از زیرحساب‌هایشان با جست‌وجو می‌خواند */
export function pruneTree(tree: readonly Branch[], search: string): readonly Branch[] {
  const words = faSearchKey(search).split(' ').filter(Boolean)
  if (words.length === 0) return tree
  const prune = (branches: readonly Branch[]): readonly Branch[] =>
    branches.flatMap((branch) => {
      const key = keyOf(branch.account)
      if (words.every((word) => key.includes(word))) return [branch]
      const children = prune(branch.children)
      return children.length > 0 ? [{ account: branch.account, children }] : []
    })
  return prune(tree)
}

export const countAccounts = (tree: readonly Branch[]): number =>
  tree.reduce((total, { children }) => total + 1 + countAccounts(children), 0)

/** کد پیشنهادی برای حساب تازه: یکی بیشتر از بزرگ‌ترین خواهرش با طول همان سطح. جا که نباشد پیشنهادی نیست. */
export function nextAccountCode(
  parent: AccountNode | null,
  siblings: readonly AccountNode[],
  levels: Pick<Levels, 'code_mode' | 'levels'>,
): string {
  const prefix = parent?.code ?? ''
  const level = (parent?.level ?? 0) + 1
  const tails = siblings.flatMap(({ code }) => {
    const tail = code.startsWith(prefix) ? code.slice(prefix.length) : ''
    return /^\d{1,9}$/u.test(tail) ? [tail] : []
  })
  const wide = Math.max(0, ...tails.map((tail) => tail.length))
  const length = levels.levels.find((item) => item.level_no === level)?.segment_length ?? (wide || 2)
  const next = String(Math.max(0, ...tails.map(Number)) + 1).padStart(length, '0')
  return levels.code_mode === 'hierarchical' && next.length > length ? '' : prefix + next
}

export const isUnder = (accounts: readonly AccountNode[], id: string, root: string): boolean => {
  const byId = new Map(accounts.map((account) => [account.id as string, account]))
  for (let at = byId.get(id); at !== undefined; at = at.parent_id === null ? undefined : byId.get(at.parent_id)) {
    if (at.id === root) return true
  }
  return false
}

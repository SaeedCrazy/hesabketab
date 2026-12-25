import type { components } from '@hk/api-client'

type Me = components['schemas']['MeOut']
type Permissions = components['schemas']['EffectivePermissionsOut']

export const COMPANY = '0190a000-0000-7000-8000-0000000000c1' as components['schemas']['MyCompany']['id']
export const MEMBERSHIP = '0190a000-0000-7000-8000-0000000000a1' as components['schemas']['MemberOut']['id']

export const SESSION = {
  id: '0190a000-0000-7000-8000-0000000000b1',
  client_kind: 'web',
  expires_at: '2030-01-01T00:00:00Z',
  idle_timeout_seconds: 1800,
  mfa_at: null,
  mfa_pending: false,
  mfa_methods: ['password'],
} as unknown as NonNullable<Me['session']>

export const TENANT = {
  id: '0190a000-0000-7000-8000-0000000000e1',
  slug: 'sample',
  display_name: 'فروشگاه نمونه',
  status: 'active',
  membership_id: MEMBERSHIP,
  is_owner: false,
} as unknown as NonNullable<Me['tenant']>

/** کاربری نمونه با نشست کامل در یک کسب‌وکار فعال */
export function aMe(changes: Partial<Me> = {}): Me {
  return {
    id: '0190a000-0000-7000-8000-0000000000d1' as Me['id'],
    kind: 'human',
    display_name: 'کاربر نمونه',
    locale: 'fa-IR',
    phone: null,
    email: null,
    has_password: true,
    totp_enabled: false,
    recovery_codes: false,
    tenant: TENANT,
    session: SESSION,
    row_version: 1,
    ...changes,
  }
}

type Limits = Permissions['permissions'][number]['limits']

/** مجوز مؤثر؛ مقدار null یعنی در همهٔ کسب‌وکار */
export function access(permissions: readonly string[] | Readonly<Record<string, Limits>>): Permissions {
  const entries: [string, Limits][] = isList(permissions)
    ? permissions.map((permission) => [permission, null])
    : Object.entries(permissions)
  return {
    membership_id: MEMBERSHIP,
    is_owner: false,
    assignments: [],
    permissions: entries.map(([permission, limits]) => ({ permission, limits })),
  }
}

const isList = (value: unknown): value is readonly string[] => Array.isArray(value)

export function aPage<T>(data: readonly T[], next: string | null = null) {
  return { data, page: { next_cursor: next, has_more: next !== null, limit: 50 } }
}

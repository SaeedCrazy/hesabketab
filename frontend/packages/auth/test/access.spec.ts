import { describe, expect, it } from 'vitest'
import { Access } from '../src/index.ts'

const A = 'a' as never
const B = 'b' as never

/** همان جدول `ScopeFilter.allows` سرور (INV-AUTHZ-04): پیش‌فرض منع */
describe('access', () => {
  const access = new Access([
    { permission: 'everywhere', limits: null },
    { permission: 'company', limits: [{ company_ids: [A] }] },
    { permission: 'branch', limits: [{ company_ids: [A], branch_ids: [B] }] },
    { permission: 'either', limits: [{ company_ids: [B], branch_ids: [B] }, { company_ids: [A] }] },
    { permission: 'warehouse', limits: [{ company_ids: [A], warehouse_ids: [B] }] },
  ])

  it('denies a permission nobody gave', () => {
    expect(access.can('missing')).toBe(false)
    expect(access.can('missing', { company: 'a' })).toBe(false)
    expect(Access.none.can('everywhere')).toBe(false)
  })

  it('without a scope asks whether the permission is held anywhere', () => {
    for (const permission of ['everywhere', 'company', 'branch', 'warehouse']) expect(access.can(permission)).toBe(true)
  })

  it.each([
    ['everywhere', {}, true],
    ['everywhere', { company: 'a' }, true],
    ['company', { company: 'a' }, true],
    ['company', { company: 'b' }, false],
    ['company', {}, false], // کار سراسری کسب‌وکار
    ['branch', { company: 'a' }, false],
    ['branch', { company: 'a', branch: 'b' }, true],
    ['either', { company: 'a' }, true],
    ['either', { company: 'b' }, false],
    ['either', { company: 'b', branch: 'b' }, true],
    ['warehouse', { company: 'a' }, false],
  ])('%s in %o → %s', (permission, scope, expected) => {
    expect(access.can(permission, scope)).toBe(expected)
  })
})

import type { IsoDate } from '@hk/jalali'
import { aPage, FakeServer } from '@hk/test-utils'
import { describe, expect, it } from 'vitest'
import { readAll } from '../src/app/queries.ts'
import { localLink, tasksOf } from '../src/components/setup-tasks.ts'
import { startOfDay } from '../src/composables/tehran.ts'
import { deviceOf } from '../src/modules/profile/device.ts'
import { currentJalaliYear, nextCode } from '../src/modules/settings/companies.ts'
import { findMember } from '../src/modules/settings/members.ts'
import {
  isBusinessHours,
  shownHere,
  storedAt,
  unitOf,
  type Definition,
  type Setting,
} from '../src/modules/settings/setting-kinds.ts'
import { HkProblem } from '@hk/api-client'
import { problem } from '@hk/test-utils'
import { createTestApp } from './support/app.ts'

describe('settings', () => {
  it('shows a number in the largest unit in which it is whole', () => {
    expect(unitOf('core.security.session_idle_s', 1800)).toEqual({ name: 'minute', factor: 60 })
    expect(unitOf('core.security.session_idle_s', 45)).toEqual({ name: 'second', factor: 1 })
    expect(unitOf('core.attachment.max_size_bytes', 20 * 1024 * 1024).name).toBe('mb')
    expect(unitOf('core.idempotency.retention_s', 86_400).name).toBe('day')
    expect(unitOf('something.else', 5).name).toBe('none')
  })
  it('lists only live settings of this level that the page can really change', () => {
    const one = {
      key: 'core.a',
      module: 'core',
      is_deprecated: false,
      allowed_levels: ['tenant'],
    } as unknown as Definition
    expect(shownHere(one, 'tenant')).toBe(true)
    expect(shownHere(one, 'branch')).toBe(false)
    expect(shownHere({ ...one, is_deprecated: true }, 'tenant')).toBe(false)
    expect(shownHere({ ...one, module: 'sales' }, 'tenant')).toBe(false)
    expect(shownHere({ ...one, key: 'core.calendar_display' }, 'tenant')).toBe(false)
  })
  it('finds the stored row of exactly this place, so If-Match is of the right row', () => {
    const row = (level: string, company: string | null, branch: string | null) => ({
      level,
      company_id: company,
      branch_id: branch,
    })
    const stored = [row('tenant', null, null), row('company', 'c1', null), row('branch', 'c1', 'b1')]
    const setting = { stored } as unknown as Setting
    expect(storedAt(setting, { level: 'tenant' })).toBe(stored[0])
    expect(storedAt(setting, { level: 'company', company_id: 'c1' as never })).toBe(stored[1])
    expect(storedAt(setting, { level: 'company', company_id: 'c2' as never })).toBeUndefined()
    expect(isBusinessHours({ start: '08:00', end: '20:00', weekend: [5] })).toBe(true)
    expect(isBusinessHours('08:00')).toBe(false)
  })
})

describe('companies', () => {
  it('proposes the current Jalali year, with 30 Esfand only in a leap year', () => {
    expect(currentJalaliYear('2025-03-20' as IsoDate)).toEqual({ start_date: '2024-03-20', end_date: '2025-03-20' })
    expect(currentJalaliYear('2025-03-21' as IsoDate)).toEqual({ start_date: '2025-03-21', end_date: '2026-03-20' })
  })
  it('proposes a short code that is free', () => {
    expect(nextCode([])).toBe('1')
    expect(nextCode([{ code: 'main' }, { code: '7' }, { code: '12' }, { code: '9999999999999' }])).toBe('13')
  })
})

describe('reading whole lists', () => {
  it('follows the cursor to the end', async () => {
    const seen: (string | undefined)[] = []
    const rows = await readAll((page) => {
      seen.push(page.cursor)
      const at = seen.length
      return Promise.resolve({ data: [at], page: { next_cursor: at < 3 ? `c${String(at)}` : null } })
    })
    expect(rows).toEqual([1, 2, 3])
    expect(seen).toEqual([undefined, 'c1', 'c2'])
  })
  it('finds a member on a later page and says when there is none', async () => {
    const server = new FakeServer().on('GET /core/members', ({ query }) =>
      query.get('cursor') === null ? aPage([{ id: 'a' }], 'next') : aPage([{ id: 'b' }]),
    )
    const { api } = await createTestApp({ server })
    const { signal } = new AbortController()
    expect((await findMember(api, 'b', signal))?.id).toBe('b')
    expect(await findMember(api, 'z', signal)).toBeNull()
  })
})

describe('small helpers', () => {
  it('a day begins at midnight in Tehran', () => {
    expect(new Date(startOfDay('2026-12-25' as IsoDate)).toISOString()).toBe('2026-12-24T20:30:00.000Z')
    expect(startOfDay('2026-12-31' as IsoDate, 1)).toBe('2027-01-01T00:00:00+03:30')
  })
  it('setup tasks come from both problems, and only a path of this app becomes a link', async () => {
    const task = { code: 'x', title_key: 'onboarding.x', link: '/settings/members' }
    const of = async (code: string, params: object) => tasksOf(await HkProblem.from(problem(409, code, { params })))
    expect(await of('core.setup.required', { setup_tasks: [task, 'junk', null] })).toEqual([task])
    expect(await of('ledger.mapping.setup_required', { tasks: [task] })).toEqual([task])
    expect(await of('core.setup.required', {})).toEqual([])
    expect(await of('core.approval.not_found', { tasks: [task] })).toEqual([])
    expect(localLink('/settings/members')).toBe('/settings/members')
    for (const link of ['https://elsewhere.test', '//elsewhere.test', '/\\elsewhere.test', 'javascript:alert(1)', ''])
      expect(localLink(link), link).toBeNull()
  })
  it('names the browser and the system of a device', () => {
    const chrome =
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36'
    expect(deviceOf(chrome)).toEqual({ browser: 'Chrome', system: 'Windows' })
    expect(deviceOf(`${chrome} Edg/140.0.0.0`)).toEqual({ browser: 'Edge', system: 'Windows' })
    expect(
      deviceOf('Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Safari/604.1'),
    ).toEqual({
      browser: 'Safari',
      system: 'iOS',
    })
    expect(deviceOf('curl/8')).toBeNull()
    expect(deviceOf(null)).toBeNull()
  })
})

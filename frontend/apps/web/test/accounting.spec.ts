import type { IsoDate } from '@hk/jalali'
import { describe, expect, it } from 'vitest'
import {
  growTree,
  isUnder,
  nextAccountCode,
  pruneTree,
  type AccountNode,
  type Branch,
} from '../src/modules/accounting/chart.ts'
import { freeCode, freeSlot, type DimensionType } from '../src/modules/accounting/dimensions.ts'
import { proposeYear, STEPS } from '../src/modules/accounting/fiscal.ts'
import {
  byModule,
  comingRule,
  defaultRule,
  type PostingKey,
  type PostingRule,
} from '../src/modules/accounting/mapping.ts'

const day = (iso: string): IsoDate => iso as IsoDate
const account = (id: string, code: string, parent: string | null, name = `حساب ${code}`, level = 1) =>
  ({ id, code, parent_id: parent, name, level }) as unknown as AccountNode

const CHART = [
  account('cash', '1101', 'liquid', 'صندوق', 3),
  account('sales', '6', null, 'درآمد'),
  account('assets', '1', null, 'دارایی‌ها'),
  account('liquid', '11', 'assets', 'موجودی نقد', 2),
  account('bank', '1102', 'liquid', 'بانک', 3),
  account('tenth', '10', null, 'دهم'),
]
const outline = (tree: readonly Branch[]): string =>
  tree.map(({ account: { code }, children }) => code + (children.length ? `(${outline(children)})` : '')).join(' ')

describe('chart of accounts', () => {
  it('grows a tree in the order of the codes and never loses an account', () => {
    expect(outline(growTree(CHART))).toBe('1(11(1101 1102)) 6 10')
    expect(outline(growTree([account('x', '1101', 'not-in-the-list')]))).toBe('1101')
  })
  it('finds by name or by a code in Persian, Arabic or Latin digits, with the path to it', () => {
    const tree = growTree(CHART)
    for (const typed of ['1101', '۱۱۰۱', '١١٠١', 'صندوق'])
      expect(outline(pruneTree(tree, typed)), typed).toBe('1(11(1101))')
    expect(outline(pruneTree(tree, 'موجودي نقد'))).toBe('1(11(1101 1102))') // ی عربی؛ زیرحساب‌ها هم دیده می‌شوند
    expect(pruneTree(tree, 'چیزی که نیست')).toEqual([])
    expect(pruneTree(tree, '  ')).toBe(tree)
  })
  it('proposes the next code of the same length, and nothing when the level is full', () => {
    const levels = { code_mode: 'hierarchical', levels: [{ level_no: 3, segment_length: 2 }] } as never
    const [cash, , , liquid, bank] = CHART as [AccountNode, AccountNode, AccountNode, AccountNode, AccountNode]
    expect(nextAccountCode(liquid, [cash, bank], levels)).toBe('1103')
    expect(nextAccountCode(liquid, [], levels)).toBe('1101')
    expect(nextAccountCode(liquid, [account('last', '1199', 'liquid')], levels)).toBe('')
    expect(
      nextAccountCode(null, [account('a', '7', null), account('b', 'X9', null)], {
        ...(levels as object),
        levels: [],
      } as never),
    ).toBe('8')
  })
  it('an account cannot be moved under itself', () => {
    expect(isUnder(CHART, 'cash', 'assets')).toBe(true)
    expect(isUnder(CHART, 'cash', 'cash')).toBe(true)
    expect(isUnder(CHART, 'assets', 'cash')).toBe(false)
  })
})

const daysBetween = (from: string, to: string): number => (Date.parse(to) - Date.parse(from)) / 86_400_000

describe('fiscal years (Jalali)', () => {
  const today = day('2026-12-25') // ۴ دی ۱۴۰۵
  it('proposes the current Jalali year first', () => {
    expect(proposeYear([], today)).toEqual({ code: '1405', start: '2026-03-21', end: '2027-03-20' })
  })
  it('follows the last year without a gap, 366 days in a leap year and 365 otherwise', () => {
    // ۱۴۰۳ و ۱۴۰۸ کبیسه‌اند
    let end = proposeYear([], day('2024-06-01')).end
    const lengths: Record<string, number> = {}
    for (let i = 0; i < 6; i += 1) {
      const next = proposeYear([{ end_date: end }], today)
      expect(daysBetween(end, next.start)).toBe(1)
      lengths[next.code] = daysBetween(next.start, next.end) + 1
      end = next.end
    }
    expect(lengths).toEqual({ 1404: 365, 1405: 365, 1406: 365, 1407: 365, 1408: 366, 1409: 365 })
  })
  it('a year that starts on another day keeps its start, also from 30 Esfand of a leap year', () => {
    const mehr = proposeYear([{ end_date: day('2026-09-22') }, { end_date: day('2025-09-22') }], today) // آخرین سال، نه آخرین ردیف
    expect(mehr).toEqual({ code: '1405', start: '2026-09-23', end: '2027-09-22' })
    const esfand = proposeYear([{ end_date: day('2025-03-19') }], today) // ۲۹ اسفند ۱۴۰۳
    expect(esfand).toEqual({ code: '1403', start: '2025-03-20', end: '2026-03-19' })
  })
  it('offers from each state only what the server accepts; opening again always asks why', () => {
    const moves = Object.entries(STEPS).flatMap(([from, steps]) => steps.map(({ to }) => `${from}>${to}`))
    expect(moves).toEqual([
      'open>soft_closed',
      'open>closed',
      'soft_closed>closed',
      'soft_closed>open',
      'closed>open',
      'closed>locked',
      'locked>closed',
    ])
    for (const step of Object.values(STEPS).flat())
      expect(step.needsReason, step.name).toBe(step.name === 'reopen' || step.name === 'unlock')
  })
})

describe('default accounts', () => {
  const rule = (changes: Partial<PostingRule>) =>
    ({
      posting_key: 'sales.revenue',
      is_active: true,
      conditions: {},
      priority: 100,
      valid_from: day('2026-01-01'),
      valid_to: day('9999-12-31'),
      ...changes,
    }) as PostingRule
  const today = '2026-12-25'
  it('shows the rule of today, not a conditional, retired or future one', () => {
    const now = rule({ valid_to: day('2026-12-31') })
    const rules = [
      rule({ conditions: { branch_id: 'x' }, priority: 1 }),
      rule({ is_active: false, priority: 1 }),
      rule({ posting_key: 'other', priority: 1 }),
      now,
      rule({ priority: 200 }),
      rule({ valid_from: day('2027-01-01') }),
    ]
    expect(defaultRule(rules, 'sales.revenue', today)).toBe(now)
    expect(defaultRule(rules, 'sales.revenue', '2026-12-31')).toBe(now)
    expect(defaultRule(rules, 'nothing', today)).toBeUndefined()
  })
  it('shows the nearest change that has not started yet', () => {
    const near = rule({ valid_from: day('2027-01-01') })
    expect(comingRule([rule({ valid_from: day('2027-03-01') }), near, rule({})], 'sales.revenue', today)).toBe(near)
    expect(comingRule([rule({ valid_from: day(today) })], 'sales.revenue', today)).toBeUndefined()
  })
  it('groups the keys by module in the order of the server', () => {
    const keys = ['sales', 'core', 'sales'].map((owner_module, index) => ({
      owner_module,
      key: String(index),
    })) as unknown as PostingKey[]
    expect(byModule(keys).map(({ module, keys: own }) => `${module}:${own.map(({ key }) => key).join()}`)).toEqual([
      'sales:0,2',
      'core:1',
    ])
  })
})

describe('dimension types', () => {
  const type = (slot: number, code: string, is_active = true) => ({ slot, code, is_active }) as unknown as DimensionType
  it('a new type takes the least used free slot and a code the user never sees', () => {
    expect(freeSlot([])).toBe(4)
    expect(freeSlot([type(4, 'a'), type(5, 'b')])).toBe(6)
    expect(freeSlot([type(4, 'a'), type(5, 'b'), type(6, 'c'), type(6, 'd'), type(4, 'e')])).toBe(5)
    expect(freeSlot([type(4, 'a', false), type(5, 'b'), type(6, 'c')])).toBe(4)
    expect(freeCode([type(4, 'custom_1'), type(5, 'custom_3')])).toBe('custom_2')
  })
})

import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { ENTRY_LIMIT, LAZY_LIMIT, webJsChecks } from '../scripts/size-budget.ts'

let root = ''
const put = (name: string, code: string) => {
  writeFileSync(join(root, 'dist', name), code)
}
const files = (name: RegExp) =>
  webJsChecks(join(root, 'dist'), root)
    .find((c) => name.test(c.name))
    ?.path.map((p) => p.replace('dist/assets/', ''))
    .sort()

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), 'hk-size-'))
  mkdirSync(join(root, 'dist/assets'), { recursive: true })
  put('index.html', '<script type="module" crossorigin src="/assets/index-AAAAAAAA.js"></script>')
  put('assets/index-AAAAAAAA.js', 'import{v as a}from"./vendor-BBBBBBBB.js";a(()=>import("./HomePage-CCCCCCCC.js"))')
  put('assets/vendor-BBBBBBBB.js', 'export const v=1')
  put('assets/HomePage-CCCCCCCC.js', 'import"./index-AAAAAAAA.js";import{m}from"./money-DDDDDDDD.js";m()')
  put('assets/money-DDDDDDDD.js', 'export const m=1')
})
afterEach(() => {
  rmSync(root, { recursive: true, force: true })
})

describe('web JS budget from the build output (INV-FE-06)', () => {
  it('measures the entry with its static imports and the first route', () => {
    expect(files(/entry JS/u)).toEqual([
      'HomePage-CCCCCCCC.js',
      'index-AAAAAAAA.js',
      'money-DDDDDDDD.js',
      'vendor-BBBBBBBB.js',
    ])
    expect(webJsChecks(join(root, 'dist'), root).map((c) => c.limit)).toEqual([ENTRY_LIMIT])
  })
  it('gives every chunk a budget, whatever its name', () => {
    put('assets/ReportsPage-EEEEEEEE.js', 'import{m}from"./money-DDDDDDDD.js";import{c}from"./chart-FFFFFFFF.js";c(m)')
    put('assets/chart-FFFFFFFF.js', 'export const c=1')
    // نامی که glob قدیمی «index-*.js» جزو ورودی می‌شمرد
    put('assets/index-GGGGGGGG.js', 'export default 1')
    const lazy = webJsChecks(join(root, 'dist'), root).filter((c) => c.limit === LAZY_LIMIT)
    expect(lazy.map((c) => /lazy chunk (\S+)/u.exec(c.name)?.[1]).sort()).toEqual(['ReportsPage', 'chart', 'index'])
    expect(files(/ReportsPage/u)).toEqual(['ReportsPage-EEEEEEEE.js', 'chart-FFFFFFFF.js'])
  })
  it('finds chunks outside assets too', () => {
    put('worker.js', 'self.x=1')
    expect(webJsChecks(join(root, 'dist'), root).some((c) => c.path.includes('dist/worker.js'))).toBe(true)
  })
  it('fails loudly instead of measuring nothing', () => {
    expect(() => webJsChecks(join(root, 'none'), root)).toThrow(/run the build first/u)
    put('assets/index-AAAAAAAA.js', 'import"./gone-HHHHHHHH.js"')
    expect(() => webJsChecks(join(root, 'dist'), root)).toThrow(/gone-HHHHHHHH\.js is imported but missing/u)
    put('index.html', '<div></div>')
    expect(() => webJsChecks(join(root, 'dist'), root)).toThrow(/no entry script/u)
  })
})

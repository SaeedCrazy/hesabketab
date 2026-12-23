import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { ERROR_CODES, isErrorCode } from '../src/index.ts'

type Tree = { [k: string]: string | Tree }

const messages = (lang: string): Tree =>
  JSON.parse(readFileSync(new URL(`../../i18n/src/locales/${lang}/errors.json`, import.meta.url), 'utf8')) as Tree

const at = (tree: Tree, path: string): string | Tree | undefined =>
  path
    .split('.')
    .reduce<string | Tree | undefined>((node, key) => (typeof node === 'object' ? node[key] : undefined), tree)

describe('error codes of the backend catalogue', () => {
  it.each(['fa', 'en'])('every code has a title and a detail in %s', (lang) => {
    const tree = messages(lang)
    const missing = Object.keys(ERROR_CODES).filter(
      (code) =>
        typeof at(tree, `errors.${code}.title`) !== 'string' || typeof at(tree, `errors.${code}.detail`) !== 'string',
    )
    expect(missing).toEqual([])
  })
  it('recognises its own codes only', () => {
    expect(isErrorCode('core.concurrency.stale')).toBe(true)
    expect(isErrorCode('core.concurrency.unknown')).toBe(false)
    expect(isErrorCode('toString')).toBe(false)
  })
  it('keeps the status the client acts on', () => {
    expect(ERROR_CODES['core.concurrency.stale'].status).toBe(412)
    expect(ERROR_CODES['core.concurrency.precondition_required'].status).toBe(428)
  })
})

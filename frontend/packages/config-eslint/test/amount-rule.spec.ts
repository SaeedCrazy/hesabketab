import { ESLint } from 'eslint'
import { fileURLToPath } from 'node:url'
import tseslint from 'typescript-eslint'
import { describe, expect, it } from 'vitest'
import noAmountArithmetic from '../src/rules/no-amount-arithmetic.ts'

const fixtureDir = fileURLToPath(new URL('./fixtures/amount/', import.meta.url))

const lint = async (file: string) => {
  const eslint = new ESLint({
    cwd: fixtureDir,
    overrideConfigFile: true,
    overrideConfig: [
      {
        files: ['**/*.ts'],
        languageOptions: {
          parser: tseslint.parser,
          parserOptions: { projectService: true, tsconfigRootDir: fixtureDir },
        },
        plugins: { hk: { rules: { 'no-amount-arithmetic': noAmountArithmetic } } },
        rules: { 'hk/no-amount-arithmetic': 'error' },
      },
    ],
  })
  const [result] = await eslint.lintFiles([file])
  return result?.messages ?? []
}

describe('hk/no-amount-arithmetic (typed)', () => {
  it('reports arithmetic, ordering, string equality and float conversion on Amount', async () => {
    const messages = await lint('bad.ts')
    const lines = messages.map((m) => m.line).sort((a, b) => a - b)
    // هر سطر نشانه‌دار «// ✗» در bad.ts باید دقیقاً یک خطا داشته باشد
    expect(messages.every((m) => m.ruleId === 'hk/no-amount-arithmetic')).toBe(true)
    expect(lines).toEqual([9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21])
  })

  it('allows string handling, null checks and money API calls', async () => {
    expect(await lint('good.ts')).toEqual([])
  })
})

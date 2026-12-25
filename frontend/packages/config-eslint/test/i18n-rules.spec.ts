import vueI18n from '@intlify/eslint-plugin-vue-i18n'
import { ESLint } from 'eslint'
import * as jsoncParser from 'jsonc-eslint-parser'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import vueParser from 'vue-eslint-parser'
import { LOCALE_FOLDER } from '../src/index.ts'

/**
 * `glob` و `parse5` این plugin با override به major بعدی رفته‌اند (ADR 0007 §۲؛ وصلهٔ امنیتی در major خودشان نیست).
 * شکست بی‌صدای آن‌ها قاعده‌ها را از کار می‌اندازد، نه lint را: فایل زبان پیدا نمی‌شود یا HTML دیده نمی‌شود. این آزمون هر دو
 * مسیر را روی یک نمونه می‌سنجد.
 */
const cwd = fileURLToPath(new URL('./fixtures/i18n/', import.meta.url))

const lint = async (file: string) => {
  const settings = {
    'vue-i18n': {
      localeDir: { pattern: `${cwd}locales/*/*.json`, localeKey: 'path', localePattern: LOCALE_FOLDER },
      messageSyntaxVersion: '^11.0.0',
    },
  }
  const plugins = { '@intlify/vue-i18n': vueI18n as unknown as ESLint.Plugin }
  const eslint = new ESLint({
    cwd,
    overrideConfigFile: true,
    overrideConfig: [
      {
        files: ['**/*.vue'],
        plugins,
        settings,
        languageOptions: { parser: vueParser },
        rules: { '@intlify/vue-i18n/no-missing-keys': 'error' },
      },
      {
        files: ['**/locales/*/*.json'],
        plugins,
        settings,
        languageOptions: { parser: jsoncParser },
        rules: {
          '@intlify/vue-i18n/no-html-messages': 'error',
          '@intlify/vue-i18n/valid-message-syntax': 'error',
        },
      },
    ],
  })
  const [result] = await eslint.lintFiles([file])
  return (result?.messages ?? []).map((m) => `${String(m.line)} ${m.ruleId ?? m.message}`)
}

describe('vue-i18n rules with the overridden glob and parse5 (INV-FE-01)', () => {
  it('finds the locale file through glob: only the missing key is reported', async () => {
    expect(await lint('src/App.vue')).toEqual(['6 @intlify/vue-i18n/no-missing-keys'])
  })
  it('reads the language from the folder and joins the files of every module', async () => {
    expect(await lint('src/Modules.vue')).toEqual(['7 @intlify/vue-i18n/no-missing-keys'])
  })
  it('sees HTML through parse5 and rejects a broken message', async () => {
    expect(await lint('locales/fa/sample.json')).toEqual([
      '3 @intlify/vue-i18n/no-html-messages',
      '4 @intlify/vue-i18n/valid-message-syntax',
    ])
  })
})

/**
 * پیکربندی مشترک ESLint فرانت حساب‌کتاب (job `lint-fe` در ۰۱ §۵-۱۶):
 * Vue، TypeScript با اطلاعات نوع، i18n (`no-raw-text` و کلید ناموجود در fa)، و قاعده‌های اختصاصی `hk/*`:
 * - `hk/no-physical-direction`: utility فیزیکی چپ و راست ممنوع (۰۱ §۵-۲۳-۶)
 * - `hk/no-bare-outline-none`: حذف حلقهٔ فوکوس بی‌جایگزین ممنوع (۰۱ §۵-۲۳-۱۰)
 * - `hk/no-amount-arithmetic`: حساب و تبدیل به number روی `Amount` ممنوع (D-29، ۰۱ §۵-۲۳-۸)
 */
import js from '@eslint/js'
import vueI18n from '@intlify/eslint-plugin-vue-i18n'
import type { ESLint, Linter } from 'eslint'
import { defineConfig } from 'eslint/config'
import prettier from 'eslint-config-prettier'
import vue from 'eslint-plugin-vue'
import globals from 'globals'
import * as jsoncParser from 'jsonc-eslint-parser'
import tseslint from 'typescript-eslint'
import vueParser from 'vue-eslint-parser'
import noAmountArithmetic from './rules/no-amount-arithmetic.ts'
import noBareOutlineNone from './rules/no-bare-outline-none.ts'
import noPhysicalDirection from './rules/no-physical-direction.ts'

export { classTokens, physicalHit, utilityOf } from './rules/class-tokens.ts'

export const hkPlugin: ESLint.Plugin = {
  meta: { name: 'eslint-plugin-hk', version: '2026.11.0' },
  rules: {
    'no-physical-direction': noPhysicalDirection,
    'no-bare-outline-none': noBareOutlineNone,
    'no-amount-arithmetic': noAmountArithmetic,
  },
}

export interface HkConfigOptions {
  /** ریشهٔ فضای کاری (پوشهٔ frontend) برای projectService */
  rootDir: string
  /** الگوی مطلق فایل‌های پیام هر ماژول (مثل `<root>/packages/i18n/src/locales/*\/*.json`)؛ نام پوشه زبان است */
  localeGlob: string
}

/** `…/locales/fa/ledger.json` ← `fa` */
export const LOCALE_FOLDER = '^.*/(?<locale>[a-z]{2})/[^/]+\\.json$'

const RAW_TEXT_IGNORE = '^[\\s\\d۰-۹٬٫.,:;/()\\[\\]{}#%+*=×÷·•–—|<>!?«»"\'-]*$'

export function hkConfig(options: HkConfigOptions): Linter.Config[] {
  const typed = {
    projectService: true,
    tsconfigRootDir: options.rootDir,
    extraFileExtensions: ['.vue'],
  }
  return defineConfig(
    {
      name: 'hk/ignores',
      ignores: [
        '**/node_modules/**',
        '**/dist/**',
        '**/dist-*/**',
        '**/coverage/**',
        '**/test-results/**',
        '**/playwright-report/**',
        '**/test/fixtures/**',
      ],
    },
    { name: 'hk/js', files: ['**/*.{js,mjs,cjs,ts,mts,vue}'], ...js.configs.recommended },
    {
      name: 'hk/typescript',
      files: ['**/*.{ts,mts,vue}'],
      extends: [tseslint.configs.strictTypeChecked],
      languageOptions: {
        parserOptions: typed,
      },
      rules: {
        '@typescript-eslint/consistent-type-imports': 'error',
        '@typescript-eslint/no-import-type-side-effects': 'error',
        '@typescript-eslint/restrict-template-expressions': ['error', { allowNumber: true }],
        '@typescript-eslint/no-confusing-void-expression': 'off',
      },
    },
    {
      name: 'hk/vue',
      files: ['**/*.vue'],
      extends: [vue.configs['flat/recommended']],
      languageOptions: {
        parser: vueParser,
        parserOptions: { ...typed, parser: tseslint.parser, sourceType: 'module' },
        globals: globals.browser,
      },
      rules: {
        'vue/block-lang': ['error', { script: { lang: 'ts' } }],
        'vue/component-api-style': ['error', ['script-setup']],
        'vue/define-macros-order': [
          'error',
          { order: ['defineOptions', 'defineModel', 'defineProps', 'defineEmits', 'defineSlots'] },
        ],
        // props نوع‌دار اختیاری بی پیش‌فرض همان undefined است (TypeScript آن را می‌سنجد)
        'vue/require-default-prop': 'off',
        'vue/no-v-html': 'error',
        'vue/require-explicit-emits': 'error',
        'vue/no-unused-refs': 'error',
        'vue/no-useless-v-bind': 'error',
        'vue/prefer-true-attribute-shorthand': 'error',
        'vue/component-name-in-template-casing': [
          'error',
          'PascalCase',
          { registeredComponentsOnly: false, ignores: ['/^router-/', 'i18n-t'] },
        ],
        'vue/multi-word-component-names': 'off',
      },
    },
    {
      name: 'hk/i18n',
      files: ['**/*.vue'],
      plugins: { '@intlify/vue-i18n': vueI18n as unknown as ESLint.Plugin },
      settings: {
        'vue-i18n': {
          localeDir: { pattern: options.localeGlob, localeKey: 'path', localePattern: LOCALE_FOLDER },
          messageSyntaxVersion: '^11.0.0',
        },
      },
      rules: {
        '@intlify/vue-i18n/no-raw-text': [
          'error',
          {
            ignorePattern: RAW_TEXT_IGNORE,
            attributes: { '/.+/': ['title', 'aria-label', 'placeholder', 'alt', 'label'] },
          },
        ],
        '@intlify/vue-i18n/no-missing-keys': 'error',
        '@intlify/vue-i18n/no-html-messages': 'error',
        '@intlify/vue-i18n/no-v-html': 'error',
        '@intlify/vue-i18n/valid-message-syntax': 'error',
      },
    },
    {
      name: 'hk/i18n-messages',
      files: ['**/locales/*/*.json'],
      plugins: { '@intlify/vue-i18n': vueI18n as unknown as ESLint.Plugin },
      languageOptions: { parser: jsoncParser },
      settings: {
        'vue-i18n': {
          localeDir: { pattern: options.localeGlob, localeKey: 'path', localePattern: LOCALE_FOLDER },
          messageSyntaxVersion: '^11.0.0',
        },
      },
      rules: {
        '@intlify/vue-i18n/valid-message-syntax': 'error',
        '@intlify/vue-i18n/no-html-messages': 'error',
      },
    },
    {
      name: 'hk/rules',
      files: ['**/*.{ts,mts,vue}'],
      plugins: { hk: hkPlugin },
      rules: {
        'hk/no-physical-direction': 'error',
        'hk/no-bare-outline-none': 'error',
        'hk/no-amount-arithmetic': 'error',
      },
    },
    {
      name: 'hk/node-files',
      files: [
        '**/*.config.{ts,mts,js}',
        '**/scripts/**/*.{ts,mjs,js}',
        '**/test/**/*.ts',
        'e2e/**/*.ts',
        '**/e2e/**/*.ts',
      ],
      languageOptions: { globals: globals.node },
    },
    {
      name: 'hk/browser-files',
      files: ['**/src/**/*.ts'],
      languageOptions: { globals: globals.browser },
    },
    {
      name: 'hk/js-untyped',
      files: ['**/*.{js,mjs,cjs}'],
      extends: [tseslint.configs.disableTypeChecked],
      languageOptions: { globals: globals.node },
    },
    { name: 'hk/prettier', ...prettier },
  )
}

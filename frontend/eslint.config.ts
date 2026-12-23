// حساب‌کتاب — پیکربندی ESLint کل فضای کاری فرانت (۰۱ §۵-۱۶ job `lint-fe`).
// هر بسته `eslint .` را در پوشهٔ خودش اجرا می‌کند و ESLint این فایل را با جست‌وجوی رو به بالا پیدا می‌کند.
import { hkConfig } from '@hk/config-eslint'

const rootDir = import.meta.dirname

export default hkConfig({
  rootDir,
  localeGlob: `${rootDir}/packages/i18n/src/locales/*/*.json`,
})

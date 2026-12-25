import type { components } from '@hk/api-client'

export type Policy = components['schemas']['ApprovalPolicyOut']
export type PolicyStep = components['schemas']['PolicyStep']

/** کارهایی که سرور امروز پیش از انجامشان تأیید می‌پرسد. `amount` یعنی سیاست می‌تواند فقط از یک مبلغ به بالا باشد. */
export const SUBJECTS = [
  { code: 'ledger.fiscal_period', amount: false },
  { code: 'ledger.journal', amount: true },
] as const

export const hasAmount = (subject: string): boolean => SUBJECTS.some(({ code, amount }) => code === subject && amount)

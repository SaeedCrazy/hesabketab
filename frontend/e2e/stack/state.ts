import { mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import type { Person } from './people.ts'

/** آنچه آزمون‌ها از نصب زنده می‌خوانند. رمزها مال همان اجرا هستند و با پایگاه داده‌اش از میان می‌روند. */
export interface StackState {
  webPort: number
  apiPort: number
  database: string
  smsLog: string
  tenants: Record<'main' | 'second' | 'frozen', { slug: string; name: string; company: string }>
  people: Record<'owner' | 'manager' | 'accountant' | 'seller' | 'frozenOwner', Person>
  /** نشست باز هر شخص در کسب‌وکار خودش (کوکی‌ها) */
  sessions: Record<string, Record<string, string>>
}

const folder = join(import.meta.dirname, '..', '.stack')
const file = join(folder, 'state.json')

export function writeState(state: StackState): void {
  mkdirSync(folder, { recursive: true, mode: 0o700 })
  writeFileSync(file, JSON.stringify(state, null, 2), { mode: 0o600 })
}

export const readState = (): StackState => JSON.parse(readFileSync(file, 'utf8')) as StackState

export const forgetState = (): void => rmSync(folder, { recursive: true, force: true })

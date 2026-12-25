import { randomBytes, randomInt } from 'node:crypto'
import { copyFileSync, existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { listening, run, sleep, start, stop, type Service } from './process.ts'
import { POSTGRES, psql } from './psql.ts'

/**
 * یک نصب تازه و واقعی: پایگاه دادهٔ خالی، `hk migrate`، کسب‌وکارهایی که با همان فرمان‌های اپراتور (`hk control` و
 * `hk tenant bootstrap`) ساخته می‌شوند، و فرایندهای API، worker و زمان‌بند. هیچ پاسخی ساختگی نیست؛ فقط پیامک به جای
 * گوشی در پروندهٔ `dev_sms.log` می‌نشیند (`HK_DEPLOYMENT=dev`).
 *
 * محیط: `PG*` خوشهٔ آزمون، `HK_E2E_DB_PREFIX` پیشوند نام پایگاه داده و `HK_E2E_BACKEND` پوشهٔ backend دیگر (مثلاً یک کپی
 * از commit معلوم). پیش‌فرض، backend همین مخزن است.
 */
const RUNTIME_ROLES = ['hk_app', 'hk_dispatcher'] as const
// آزمون‌ها از یک نشانی و با چند کاربر ثابت کار می‌کنند؛ خود سقف‌ها در آزمون‌های backend سنجیده می‌شوند
const RATE_CLASSES = ['read', 'write', 'auth.login', 'auth.login_name', 'auth.otp_send', 'auth.verify']

export interface Sms {
  to: string
  pattern?: string
  params?: Record<string, string>
}

export class Cell {
  readonly backend = resolve(process.env.HK_E2E_BACKEND ?? join(import.meta.dirname, '../../../backend'))
  readonly database = `${databasePrefix()}${randomBytes(4).toString('hex')}`
  readonly folder = mkdtempSync(join(tmpdir(), 'hk-e2e-')) // دسترسی 0700
  readonly smsLog = join(this.folder, 'dev_sms.log')
  readonly #office = join(this.folder, 'office')
  readonly #services: Service[] = []

  psql(sql: string, database = this.database): string {
    return psql(sql, database)
  }

  install(): void {
    const { database } = this
    this.psql(
      `CREATE DATABASE "${database}" ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'`,
      'postgres',
    )
    this.hk('control', 'keygen', '--dev', '--out', join(this.#office, 'keys'))
    copyFileSync(join(this.#office, 'keys', 'roots.json'), join(this.folder, 'roots.json'))
    this.hk('keys', 'init-master')
    this.hk('migrate')
    this.#openRoles()
  }

  /** کسب‌وکار تازه، با همان دو سندی که دفتر برای سلول می‌فرستد */
  bootstrap(slug: string, owner: { mobile: string; name: string }, company: string): void {
    const signing = this.#signing()
    const order = this.hk(
      ...['control', 'provision', 'new', slug, ...signing, '--owner-mobile', owner.mobile],
      ...['--owner-name', owner.name, '--company-name', company],
    )
    const allowed = ['--entitlement', 'core.companies=500', '--credit', 'credit.sms_parts=5000']
    const state = this.hk('control', 'state', 'new', slug, ...signing, ...allowed)
    const documents = ['--command', firstLine(order), '--state', firstLine(state)]
    this.hk('tenant', 'bootstrap', ...documents, '--keyring', join(this.#office, 'keys', 'keyring.json'))
  }

  setStatus(slug: string, status: 'active' | 'read_only'): void {
    const state = this.hk('control', 'state', 'set-status', slug, status, ...this.#signing(), '--reason', 'unpaid')
    this.hk('tenant', 'apply-state', firstLine(state))
  }

  async serve(port: number): Promise<void> {
    const api = this.#start('api', ['serve', '--host', '127.0.0.1', '--port', String(port), '--grace', '2'])
    this.#start('worker', ['worker', '--with-scheduler', '--grace', '2'])
    await listening(api, port)
  }

  hk(...args: string[]): string {
    return run(this.#python(), ['-m', 'hesabketab.cli', ...args], this.#environment())
  }

  /** تازه‌ترین پیامک این شماره پس از `seen` پیامک پیشین */
  async sms(mobile: string, seen: number, timeoutMs = 20_000): Promise<Sms> {
    return latestSms(this.smsLog, mobile, seen, timeoutMs)
  }

  smsCount(mobile: string): number {
    return smsTo(this.smsLog, mobile).length
  }

  async close(): Promise<void> {
    await Promise.all(this.#services.map((service) => stop(service)))
    this.psql(`DROP DATABASE IF EXISTS "${this.database}" WITH (FORCE)`, 'postgres')
    if (process.env.HK_E2E_KEEP_LOGS === '1') console.log(`logs: ${this.folder}`)
    else rmSync(this.folder, { recursive: true, force: true })
  }

  #start(name: string, args: readonly string[]): Service {
    const log = join(this.folder, `${name}.log`)
    const service = start(name, this.#python(), ['-m', 'hesabketab.cli', ...args], this.#environment(), log)
    this.#services.push(service)
    return service
  }

  #python(): string {
    const python = join(this.backend, '.venv', 'bin', 'python')
    if (!existsSync(python)) throw new Error(`${python} not found; run: uv sync --frozen --project ${this.backend}`)
    return python
  }

  #signing(): string[] {
    return ['--out', join(this.#office, 'control'), '--key', join(this.#office, 'keys', 'dev-control-1.key')]
  }

  #dsn(user: string, password: string): string {
    const { PGHOST, PGPORT } = POSTGRES
    const address = new URL(`postgresql://${PGHOST}:${PGPORT}/${this.database}`)
    address.username = user
    address.password = password
    return address.href
  }

  #environment(): NodeJS.ProcessEnv {
    const kept = Object.entries(process.env).filter(([name]) => !name.startsWith('HK_'))
    return {
      ...Object.fromEntries(kept),
      HK_DEPLOYMENT: 'dev',
      HK_PUBLIC__APP_DOMAIN: 'localhost',
      HK_HTTP__RATE_LIMITS: JSON.stringify(Object.fromEntries(RATE_CLASSES.map((name) => [name, [[100_000, 60]]]))),
      HK_OBJECT_STORE__FS_ROOT: join(this.folder, 'objects'),
      HK_KMS__MASTER_KEY_FILE: join(this.folder, 'master.key'),
      HK_SIGNING__KEYRING_FILE: join(this.folder, 'keyring.json'),
      HK_SIGNING__DEVELOPMENT_ROOTS_FILE: join(this.folder, 'roots.json'),
      HK_SIGNING__EXPORT_KEY_FILE: join(this.#office, 'keys', 'dev-export-1.key'),
      HK_DB__URL_PRIMARY: 'env://HK_E2E_APP_DSN',
      HK_DB__URL_DISPATCHER: 'env://HK_E2E_DISPATCHER_DSN',
      HK_DB__URL_DIRECT: 'env://HK_E2E_ADMIN_DSN',
      HK_E2E_APP_DSN: this.#dsn('hk_app', 'hk_app'),
      HK_E2E_DISPATCHER_DSN: this.#dsn('hk_dispatcher', 'hk_dispatcher'),
      HK_E2E_ADMIN_DSN: this.#dsn(POSTGRES.PGUSER, POSTGRES.PGPASSWORD),
    }
  }

  /** نقش‌های زمان اجرا روی خوشهٔ آزمون ورود می‌گیرند (رمز = نام نقش)، فقط اگر ورود ندارند؛ نقش مال همهٔ خوشه است */
  #openRoles(): void {
    const names = RUNTIME_ROLES.map((role) => `'${role}'`).join(',')
    const closed = this.psql(`SELECT count(*) FROM pg_roles WHERE rolname IN (${names}) AND NOT rolcanlogin`)
    if (closed === '0') return
    const roles = readFileSync(join(this.backend, '../docs/design/sql/dev_roles.sql'), 'utf8')
    this.psql(`\\set hk_dev_ok 1\nSELECT pg_advisory_lock(hashtextextended('hk-test-cluster', 0));\n${roles}`)
  }
}

export async function latestSms(file: string, mobile: string, seen: number, timeoutMs = 20_000): Promise<Sms> {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    const mine = smsTo(file, mobile)
    const last = mine.at(-1)
    if (last && mine.length > seen) return last
    await sleep(50)
  }
  throw new Error(`no new SMS for ${mobile}`)
}

export function smsTo(file: string, mobile: string): Sms[] {
  if (!existsSync(file)) return []
  const lines = readFileSync(file, 'utf8').split('\n').slice(0, -1)
  return lines.map((line) => JSON.parse(line) as Sms).filter((sms) => sms.to === mobile)
}

/** شمارهٔ ساختگی: پیش‌شمارهٔ ۰۹۰۰ به هیچ اپراتوری داده نشده است */
export const fakeMobile = (): string => `0900${String(randomInt(10_000_000)).padStart(7, '0')}`

const firstLine = (text: string): string => text.split('\n')[0] ?? ''

function databasePrefix(): string {
  const prefix = process.env.HK_E2E_DB_PREFIX ?? 'hk_e2e_'
  if (!/^[a-z][a-z0-9_]{0,40}_$/u.test(prefix)) throw new Error('HK_E2E_DB_PREFIX must look like "abc_"')
  return prefix
}

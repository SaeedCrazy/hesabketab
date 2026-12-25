import { join } from 'node:path'
import { Cell } from './cell.ts'
import { listening, start, stop, type Service } from './process.ts'
import { newPerson, Reception } from './people.ts'
import { PORTS } from './ports.ts'
import { forgetState, writeState, type StackState } from './state.ts'

/**
 * `node stack/main.ts`: نصب کامل برای آزمون مرورگر و برای توسعهٔ صفحه‌ها. با Ctrl+C (یا SIGTERM) فرایندها بسته و پایگاه
 * داده حذف می‌شود. با `--dev` به جای خروجی build، سرور توسعهٔ Vite بالا می‌آید و نشانی‌ها و حساب‌ها چاپ می‌شوند.
 */
const dev = process.argv.includes('--dev')
const apiPort = Number(process.env.HK_E2E_API_PORT ?? PORTS.api)
const webPort = Number(process.env.HK_E2E_WEB_PORT ?? (dev ? 5173 : PORTS.web))
const web = join(import.meta.dirname, '../../apps/web')

const cell = new Cell()
let site: Service | undefined
let closing = false

async function close(code: number): Promise<never> {
  if (!closing) {
    closing = true
    if (site) await stop(site)
    await cell.close().catch((error: unknown) => console.error(error))
    forgetState()
  }
  process.exit(code)
}
process.on('SIGINT', () => void close(0))
process.on('SIGTERM', () => void close(0))

const tenants: StackState['tenants'] = {
  main: { slug: 'alborz', name: 'فروشگاه البرز', company: 'فروشگاه البرز' },
  second: { slug: 'damavand', name: 'کافه دماوند', company: 'کافه دماوند' },
  frozen: { slug: 'kavir', name: 'کارگاه کویر', company: 'کارگاه کویر' },
}

async function seed(): Promise<StackState> {
  const people: StackState['people'] = {
    owner: newPerson('مهتاب نمونه'),
    manager: newPerson('سهراب نمونه'),
    accountant: newPerson('نرگس نمونه'),
    seller: newPerson('بهرام نمونه'),
    frozenOwner: newPerson('کیان نمونه'),
  }
  cell.bootstrap(tenants.main.slug, { mobile: people.owner.mobile, name: people.owner.name }, tenants.main.company)
  cell.bootstrap(tenants.second.slug, { mobile: people.owner.mobile, name: people.owner.name }, tenants.second.company)
  const frozen = people.frozenOwner
  cell.bootstrap(tenants.frozen.slug, { mobile: frozen.mobile, name: frozen.name }, tenants.frozen.company)
  await cell.serve(apiPort)

  const reception = new Reception(cell, apiPort)
  const { slug } = tenants.main
  const owner = await reception.enterWithSms(slug, people.owner)
  await reception.settle(owner, people.owner)
  const manager = await reception.join(owner, slug, people.manager, ['admin'])
  await reception.settle(manager, people.manager)
  const accountant = await reception.join(owner, slug, people.accountant, ['accountant', 'member'])
  await reception.setPassword(accountant, people.accountant)
  const seller = await reception.join(owner, slug, people.seller, ['member'])
  await reception.setPassword(seller, people.seller)
  const frozenOwner = await reception.enterWithSms(tenants.frozen.slug, frozen)
  await reception.settle(frozenOwner, frozen)
  cell.setStatus(tenants.frozen.slug, 'read_only')
  // نشست‌های مشترک در اجرایی که بیش از یک ربع طول بکشد هم تأیید دوم تازه دارند؛ آزمون‌های تأیید کهنه شخص خودشان را می‌سازند
  cell.psql(`UPDATE core.user_session SET mfa_at = now() + interval '8 hours' WHERE mfa_at IS NOT NULL`)

  const sessions = { owner, manager, accountant, seller, frozenOwner }
  return {
    webPort,
    apiPort,
    database: cell.database,
    smsLog: cell.smsLog,
    tenants,
    people,
    sessions: Object.fromEntries(Object.entries(sessions).map(([who, s]) => [who, Object.fromEntries(s.cookies)])),
  }
}

try {
  const began = Date.now()
  cell.install()
  const state = await seed()
  writeState(state)
  const args = [
    join(web, 'node_modules/vite/bin/vite.js'),
    ...(dev ? [] : ['preview']),
    ...['--port', String(webPort), '--strictPort'],
  ]
  const env = { ...process.env, HK_API_ORIGIN: `http://127.0.0.1:${String(apiPort)}` }
  site = start('web', process.execPath, args, env, join(cell.folder, 'web.log'), web)
  await listening(site, webPort)
  console.log(`ready in ${String(Math.round((Date.now() - began) / 1000))} s (database ${cell.database})`)
  if (dev) {
    for (const { slug, name } of Object.values(state.tenants)) {
      console.log(`${name}: http://${slug}.localhost:${String(webPort)}`)
    }
    for (const [who, { mobile, password }] of Object.entries(state.people)) console.log(who, mobile, password)
    console.log(`SMS: ${cell.smsLog}`)
  }
} catch (error) {
  console.error(error)
  await close(1)
}

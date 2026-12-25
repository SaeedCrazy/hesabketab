import { randomBytes } from 'node:crypto'
import type { APIResponse, BrowserContext, Locator, Page, Route } from '@playwright/test'
import { latestSms, smsTo } from '../stack/cell.ts'
import { Session, text, type Json } from '../stack/client.ts'
import { newPerson, Reception, type Person } from '../stack/people.ts'
import { psql } from '../stack/psql.ts'
import { readState, type StackState } from '../stack/state.ts'
import { expect, test as base } from './hk.ts'
import { jalaliYear } from './year.ts'

/**
 * آزمون‌های برنامهٔ وب روی نصب زندهٔ `stack/main.ts`. چیزی که آزمونی عوضش می‌کند مال خود همان آزمون است: شخص تازه با
 * `newcomer` و شرکت تازه با `company`؛ پس آزمون‌ها هم‌زمان اجرا می‌شوند و به ترتیب هم وابسته نیستند.
 */
export interface Newcomer {
  person: Person
  session: Session
}

export class Stack {
  readonly state: StackState = readState()
  readonly reception = new Reception(
    {
      sms: (mobile, seen) => latestSms(this.state.smsLog, mobile, seen),
      smsCount: (mobile) => smsTo(this.state.smsLog, mobile).length,
    },
    this.state.apiPort,
  )

  /** نشست بازی که نصب ساخته است؛ فقط برای خواندن و برای ساختن چیزهای تازه، نه برای خروج */
  session(who: keyof StackState['people']): Session {
    const session = new Session(this.state.apiPort, this.state.tenants[who === 'frozenOwner' ? 'frozen' : 'main'].slug)
    for (const [name, value] of Object.entries(this.state.sessions[who] ?? {})) session.cookies.set(name, value)
    return session
  }

  /**
   * عضو تازهٔ فروشگاه البرز که با پیامک وارد شده است. `password` رمز هم می‌گذارد و `factor` برنامهٔ رمزساز را هم؛ نقش‌های
   * پرقدرت بی آن به هیچ صفحه‌ای نمی‌رسند.
   */
  async newcomer(
    name: string,
    roles: readonly string[],
    proof: 'sms' | 'password' | 'factor' = 'password',
  ): Promise<Newcomer> {
    this.#forgetInvitations()
    const person = newPerson(name)
    const session = await this.reception.join(this.session('owner'), this.state.tenants.main.slug, person, roles)
    if (proof === 'factor') await this.reception.settle(session, person)
    if (proof === 'password') await this.reception.setPassword(session, person)
    return { person, session }
  }

  /**
   * ورود تازه‌ای که تأیید دومش `minutes` دقیقه پیش بوده است. گذشت زمان را فقط پایگاه داده می‌سازد؛ نشست تازه است و سرور هنوز چیزی
   * از آن به یاد ندارد.
   */
  async stale(person: Person, first: Session, minutes = 16): Promise<Session> {
    const { id } = await first.ok('GET', '/me')
    const session = await this.reception.enterWithPassword(this.state.tenants.main.slug, person)
    const past = `now() - interval '${String(minutes)} minutes'`
    this.sql(`UPDATE core.user_session SET mfa_at = ${past} WHERE user_id = '${String(id)}'`)
    return session
  }

  /** همان شخص در کسب‌وکار دیگرش، با توکن تحویل */
  async elsewhere(who: keyof StackState['people'], tenant: keyof StackState['tenants']): Promise<Session> {
    const here = this.session(who)
    const { slug, name } = this.state.tenants[tenant]
    const { data } = await here.ok('GET', '/me/tenants?limit=50')
    const target = (data as Json[]).find((one) => one['display_name'] === name)
    const handoff = await here.ok('POST', '/auth/switch-tenant', { tenant_id: target?.['id'] })
    const there = this.reception.open(slug)
    await there.ok('POST', '/auth/session-handoff', { handoff_token: text(handoff, 'handoff_token') })
    return there
  }

  /** پیوند دعوتی که به گوشی این شخص رسیده است */
  async invite(person: Person, roles: readonly string[]): Promise<string> {
    this.#forgetInvitations()
    return this.reception.invite(
      this.session('owner'),
      person,
      await this.reception.roleIds(this.session('owner'), roles),
    )
  }

  /** سقف ساعتی دعوت (۳۰ برای هر کسب‌وکار) در backend سنجیده می‌شود؛ تعداد آزمون‌های این‌جا نباید به آن بند باشد */
  #forgetInvitations(): void {
    this.sql(`DELETE FROM core.rate_limit_counter WHERE bucket_key LIKE 'auth_otp_send:%'`)
  }

  /** شرکت تازه با سال مالی امسال */
  async company(name: string): Promise<string> {
    const { start_date, end_date } = jalaliYear()
    const made = await this.session('owner').ok('POST', '/core/companies', {
      name,
      code: newCode(),
      entity_type: 'legal',
      first_fiscal_year: { start_date, end_date },
    })
    return text(made, 'id')
  }

  /**
   * شرکتی که هنوز نه کدینگ دارد، نه سال مالی و نه حساب پیش‌فرض. سرور هر شرکت تازه را با این سه می‌سازد، ولی شرکتی که از نسخهٔ
   * پیشین مانده یا کدینگش را خالی کرده‌اند به آن‌ها می‌رسد و باید راهش را در برنامه پیدا کند.
   */
  async bareCompany(name: string): Promise<string> {
    const id = await this.company(name)
    const own = ['posting_rule', 'report_account_map', 'fiscal_period', 'fiscal_year', 'account', 'coa_level']
    this.sql(
      `BEGIN; SET LOCAL session_replication_role = replica;
       ${[...own, 'company_config'].map((table) => `DELETE FROM ledger.${table} WHERE company_id = '${id}';`).join('\n')}
       COMMIT;`,
    )
    return id
  }

  /** حساب تازه‌ای در کدینگ این شرکت، زیر نخستین گروه */
  async account(companyId: string, code: string, name: string): Promise<void> {
    const owner = this.session('owner')
    const tree = await owner.ok('GET', `/ledger/companies/${companyId}/accounts/tree`)
    const parent = (tree['accounts'] as Json[]).find((one) => one['level'] === 2)
    const body = { code, name, parent_id: parent?.['id'], kind: 'posting' }
    await owner.ok('POST', `/ledger/companies/${companyId}/accounts`, body)
  }

  /** پایگاه دادهٔ همین نصب؛ فقط برای چیزی که با API شدنی نیست، مثل گذشت زمان */
  sql(statement: string): string {
    return psql(statement, this.state.database)
  }

  url(tenant: keyof StackState['tenants'], path = '/'): string {
    return `http://${this.state.tenants[tenant].slug}.localhost:${String(this.state.webPort)}${path}`
  }
}

/** مرورگر با کوکی‌های این نشست */
export async function enter(context: BrowserContext, session: Session): Promise<void> {
  await context.addCookies(
    [...session.cookies].map(([name, value]) => ({ name, value, domain: session.host, path: '/', secure: true })),
  )
}

/** درخواست‌های این مسیر که مرورگر از این پس می‌فرستد */
export function sent(page: Page, method: string, path: RegExp): { key: string | undefined; body: Json }[] {
  const found: { key: string | undefined; body: Json }[] = []
  page.on('request', (request) => {
    if (request.method() !== method || !path.test(new URL(request.url()).pathname)) return
    found.push({ key: request.headers()['idempotency-key'], body: (request.postDataJSON() ?? {}) as Json })
  })
  return found
}

export const button = (page: Page | Locator, name: string | RegExp): Locator =>
  page.getByRole('button', { name, exact: typeof name === 'string' })

/** فیلد متن با نامی که صفحه‌خوان می‌خواند (بی ستارهٔ «لازم») */
export const field = (page: Page | Locator, name: string): Locator => page.getByRole('textbox', { name, exact: true })

/** فرم شرکت تازه با کد خودش؛ کد پیشنهادی صفحه برای دو نفری که هم‌زمان می‌سازند یکی است و سرور دومی را رد می‌کند */
export async function newCompanyForm(page: Page, name: string): Promise<void> {
  await button(page, 'ساخت شرکت').click()
  await field(page, 'نام شرکت').fill(name)
  await field(page, 'کد کوتاه').fill(newCode())
}
export const newCode = (): string => `c${randomBytes(4).toString('hex')}`

/** گزینه‌ای از فهرستی که در آن می‌نویسند تا کوتاه شود */
export async function pick(scope: Page | Locator, name: string, typed: string, option: string | RegExp): Promise<void> {
  await scope.getByRole('combobox', { name, exact: true }).fill(typed)
  await scope.getByRole('option', { name: option }).first().click()
}

export const choose = (page: Page, company: string): Promise<string[]> =>
  page.getByTestId('company-switcher').selectOption({ label: company })

export const menu = (page: Page): Locator => page.getByRole('navigation', { name: 'منوی اصلی' })

/** همین درخواست را به سرور می‌رساند و پاسخ را به آزمون می‌دهد؛ Node نشانی `*.localhost` را مثل مرورگر نمی‌شناسد */
export function passOn(route: Route): Promise<APIResponse> {
  const url = new URL(route.request().url())
  const headers = { ...route.request().headers(), host: url.host }
  url.hostname = '127.0.0.1'
  return route.fetch({ url: url.href, headers })
}

export const test = base.extend<{ stack: Stack }>({
  // eslint-disable-next-line no-empty-pattern -- Playwright فقط الگوی شیء را برای fixture بی‌وابستگی می‌پذیرد
  stack: async ({}, use) => {
    await use(new Stack())
  },
})

export { expect }

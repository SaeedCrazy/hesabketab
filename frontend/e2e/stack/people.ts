import { randomBytes } from 'node:crypto'
import { fakeMobile, type Sms } from './cell.ts'
import { Session, text } from './client.ts'
import { totpCode, totpStep } from './totp.ts'

export interface Person {
  name: string
  mobile: string
  password: string
  totpSecret?: string
  /** هر کد یک بار ورود می‌دهد، بی انتظار برای گام بعدی رمزساز */
  recoveryCodes?: string[]
}

/** شخص تازه با رمزی که فقط همین اجرا می‌شناسد */
export const newPerson = (name: string): Person => ({
  name,
  mobile: fakeMobile(),
  password: `kooh-${randomBytes(9).toString('base64url')}`,
})

/** گوشی‌ها: پیامک‌هایی که این نصب فرستاده است */
export interface Phones {
  sms: (mobile: string, seen: number) => Promise<Sms>
  smsCount: (mobile: string) => number
}

export class Reception {
  readonly phones: Phones
  readonly port: number

  constructor(phones: Phones, port: number) {
    this.phones = phones
    this.port = port
  }

  open(slug: string): Session {
    return new Session(this.port, slug)
  }

  /** ورود با کد پیامکی، نخستین راه مالک یک کسب‌وکار تازه */
  async enterWithSms(slug: string, person: Person): Promise<Session> {
    const session = this.open(slug)
    await this.#answerCode(session, person, { purpose: 'login', phone: person.mobile })
    return session
  }

  /** ورود با رمز و یک کد بازیابی */
  async enterWithPassword(slug: string, person: Person): Promise<Session> {
    const session = this.open(slug)
    const login = await session.ok('POST', '/auth/login', { login: person.mobile, password: person.password })
    if (login['status'] === 'mfa_required') {
      const code = person.recoveryCodes?.shift()
      await session.ok('POST', '/auth/mfa/verify', { mfa_token: login['mfa_token'], method: 'recovery', code })
    }
    return session
  }

  /** ثبت برنامهٔ رمزساز و بعد گذاشتن رمز؛ حسابی که رمز دارد برای رمزساز تأیید دوباره می‌خواهد */
  async settle(session: Session, person: Person): Promise<void> {
    const secret = text(await session.ok('POST', '/auth/totp', {}), 'secret')
    // کد گام پیشین، تا کد همین گام برای آزمونی بماند که با رمزساز وارد می‌شود؛ لب مرز دو گام، کد همین گام
    const before = await session.call('POST', '/auth/totp/confirm', { code: totpCode(secret, totpStep() - 1) })
    const confirmed =
      before.status < 300
        ? before.body
        : await session.ok('POST', '/auth/totp/confirm', { code: totpCode(secret, totpStep()) })
    person.totpSecret = secret
    person.recoveryCodes = confirmed['recovery_codes'] as string[]
    await this.setPassword(session, person)
  }

  async setPassword(session: Session, person: Person): Promise<void> {
    await session.ok('POST', '/auth/password/change', { new_password: person.password })
  }

  async roleIds(owner: Session, roles: readonly string[]): Promise<string[]> {
    const { data } = await owner.ok('GET', '/core/roles?limit=200')
    return roles.map((code) => {
      const role = (data as { id: string; code: string }[]).find((r) => r.code === code)
      if (!role) throw new Error(`no role ${code}`)
      return role.id
    })
  }

  /** دعوت و پذیرش با همان پیوند پیامکی */
  async join(owner: Session, slug: string, person: Person, roles: readonly string[]): Promise<Session> {
    const link = await this.invite(owner, person, await this.roleIds(owner, roles))
    const [id = '', token = ''] = link.slice(link.lastIndexOf('/') + 1).split('#')
    const session = this.open(slug)
    await this.#answerCode(session, person, { purpose: 'invitation', token })
    await session.ok('POST', `/core/members/invitations/${id}/accept`, { token, display_name: person.name })
    return session
  }

  /** پیوندی که با پیامک به شخص می‌رسد */
  async invite(owner: Session, person: Person, roleIds: readonly string[]): Promise<string> {
    const seen = this.seen(person)
    await owner.ok('POST', '/core/members/invitations', {
      display_name: person.name,
      phone: person.mobile,
      role_ids: roleIds,
    })
    const sms = await this.phones.sms(person.mobile, seen)
    const link = Object.values(sms.params ?? {}).find((value) => value.includes('/invitation/'))
    if (!link) throw new Error(`the SMS has no invitation link: ${JSON.stringify(sms)}`)
    return link
  }

  async #answerCode(session: Session, person: Person, ask: Record<string, string>): Promise<void> {
    const seen = this.seen(person)
    const challenge = text(await session.ok('POST', '/auth/otp/request', ask), 'challenge')
    const code = (await this.phones.sms(person.mobile, seen)).params?.code
    await session.ok('POST', '/auth/otp/verify', { challenge, code })
  }

  seen(person: Person): number {
    return this.phones.smsCount(person.mobile)
  }
}

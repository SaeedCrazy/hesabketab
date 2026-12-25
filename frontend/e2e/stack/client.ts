import { randomUUID } from 'node:crypto'
import { request } from 'node:http'

/** پاسخ JSON یک درخواست؛ شکل دقیق را آزمونی که آن را می‌خواند می‌داند */
export type Json = Readonly<Record<string, unknown>>

export function text(body: Json, name: string): string {
  const value = body[name]
  if (typeof value !== 'string') throw new Error(`no text «${name}» in ${JSON.stringify(body)}`)
  return value
}

export interface Answer {
  status: number
  body: Json
}

/**
 * یک مرورگر کوچک برای آماده‌سازی: کوکی‌های `__Host-` را نگه می‌دارد و کوکی CSRF را در سرآیند برمی‌گرداند. اتصال به خود
 * ماشین است و کسب‌وکار از سرآیند `Host` شناخته می‌شود، پس به DNS نیازی نیست.
 */
export class Session {
  readonly port: number
  readonly host: string
  readonly cookies = new Map<string, string>()

  constructor(port: number, slug: string) {
    this.port = port
    this.host = `${slug}.localhost`
  }

  /** پاسخ 2xx، وگرنه خطا با متن پاسخ */
  async ok(method: string, path: string, body?: unknown, headers: Record<string, string> = {}): Promise<Json> {
    const answer = await this.call(method, path, body, headers)
    if (answer.status >= 300) {
      throw new Error(`${method} ${this.host}${path}: ${String(answer.status)} ${JSON.stringify(answer.body)}`)
    }
    return answer.body
  }

  call(method: string, path: string, body?: unknown, headers: Record<string, string> = {}): Promise<Answer> {
    const write = method !== 'GET'
    const payload = body === undefined ? undefined : JSON.stringify(body)
    const sent: Record<string, string> = {
      Host: this.host,
      Accept: 'application/json',
      ...(payload === undefined ? {} : { 'Content-Type': 'application/json' }),
      ...(this.cookies.size > 0 ? { Cookie: [...this.cookies].map(([k, v]) => `${k}=${v}`).join('; ') } : {}),
      ...(write ? { 'X-HK-CSRF': this.cookies.get('__Host-hk_csrf') ?? '', 'Idempotency-Key': randomUUID() } : {}),
      ...headers,
    }
    return new Promise((resolve, reject) => {
      const target = { host: '127.0.0.1', port: this.port, method, path: `/api/v1${path}`, headers: sent }
      const outgoing = request(target, (response) => {
        const chunks: Buffer[] = []
        response.on('data', (chunk: Buffer) => chunks.push(chunk))
        response.on('error', reject)
        response.on('end', () => {
          for (const line of response.headers['set-cookie'] ?? []) this.#keep(line)
          const raw = Buffer.concat(chunks).toString('utf8')
          resolve({ status: response.statusCode ?? 0, body: raw === '' ? {} : (JSON.parse(raw) as Json) })
        })
      })
      outgoing.on('error', reject)
      outgoing.end(payload)
    })
  }

  #keep(line: string): void {
    const [pair = '', ...attributes] = line.split(';').map((part) => part.trim())
    const at = pair.indexOf('=')
    const [name, value] = [pair.slice(0, at), pair.slice(at + 1)]
    if (attributes.some((a) => a.toLowerCase() === 'max-age=0')) this.cookies.delete(name)
    else this.cookies.set(name, value)
  }
}

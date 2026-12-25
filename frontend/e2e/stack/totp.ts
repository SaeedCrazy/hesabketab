import { createHmac } from 'node:crypto'

/** کد برنامهٔ رمزساز (RFC 6238: SHA-1، ۶ رقم، گام ۳۰ ثانیه) از راز base32 */
export function totpCode(secret: string, step = totpStep()): string {
  const counter = Buffer.alloc(8)
  counter.writeBigUInt64BE(BigInt(step))
  const mac = createHmac('sha1', base32(secret)).update(counter).digest()
  const offset = (mac[mac.length - 1] ?? 0) & 0x0f
  return String((mac.readUInt32BE(offset) & 0x7fffffff) % 1_000_000).padStart(6, '0')
}

export const totpStep = (atMs = Date.now()): number => Math.floor(atMs / 30_000)

function base32(text: string): Buffer {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'
  let bits = ''
  for (const char of text.replace(/[\s=]/gu, '').toUpperCase()) {
    const value = alphabet.indexOf(char)
    if (value < 0) throw new Error('the TOTP secret is not base32')
    bits += value.toString(2).padStart(5, '0')
  }
  return Buffer.from((bits.match(/.{8}/gu) ?? []).map((byte) => Number.parseInt(byte, 2)))
}

import { describe, expect, it } from 'vitest'
import { qrMatrix } from '../src/modules/auth/qr.ts'

describe('QR code of the authenticator', () => {
  /** اثر انگشت ماتریس‌هایی که با یک خوانندهٔ مستقل QR خوانده شده‌اند (همهٔ طول‌ها از ۱ تا ۳۳۱ بایت) */
  const print = async (text: string): Promise<string> => {
    const cells = qrMatrix(text)
      .map((line) => line.map((dark) => (dark ? '1' : '0')).join(''))
      .join('\n')
    const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(cells))
    return Array.from(new Uint8Array(hash).slice(0, 8), (byte) => byte.toString(16).padStart(2, '0')).join('')
  }
  it('stays exactly the code that a reader has read', async () => {
    const uri =
      'otpauth://totp/%D8%AD%D8%B3%D8%A7%D8%A8%E2%80%8C%DA%A9%D8%AA%D8%A7%D8%A8:sample?secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP&issuer=sample'
    expect(await Promise.all(['A', uri, 'x'.repeat(331)].map(print))).toEqual([
      'bc9009ae87ca68f1',
      '0bc3bae9d40577f2',
      '4e71bbf98fe1cf36',
    ])
    expect(qrMatrix('A')).toHaveLength(21)
    expect(qrMatrix('x'.repeat(331))).toHaveLength(69)
  })
  it('refuses a text that does not fit instead of cutting it', () => {
    expect(() => qrMatrix('x'.repeat(332))).toThrow(RangeError)
  })
})

import type { Amount } from './amount'

declare const a: Amount
declare const b: Amount
declare const maybe: Amount | undefined
let acc = a
declare let n: number

export const r1 = a + b // ✗
export const r2 = a - 1 // ✗
export const r3 = 2 * a // ✗
export const r4 = a / b // ✗
export const r5 = a > b // ✗
export const r6 = -a // ✗
export const r7 = Number(a) // ✗
export const r8 = parseFloat(a) // ✗
export const r9 = Math.round(maybe as Amount) // ✗
acc += b // ✗
export const r10 = +a // ✗
n = Number.parseInt(a) // ✗
export const r11 = a === b // ✗
export { acc, n }

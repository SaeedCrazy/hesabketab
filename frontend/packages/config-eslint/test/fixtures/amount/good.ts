import { add, compare, type Amount } from './amount'

declare const a: Amount
declare const b: Amount
declare const s: string

export const sum = add(a, b)
export const isNull = (a as Amount | null) === null
export const ordered = compare(a, b) > 0
export const label = `${a} ریال`
export const plain = s + s
export const len = a.length + 1

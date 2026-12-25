import type { components } from '@hk/api-client'

export type DimensionType = components['schemas']['DimensionTypeOut']
export type DimensionValue = components['schemas']['DimensionValueOut']

/** جایگاه‌های ۱ تا ۳ سند برای اشخاص و بانک، مرکز هزینه و پروژه است؛ نوع تازه کم‌مصرف‌ترین جایگاه آزاد را می‌گیرد. */
export function freeSlot(types: readonly DimensionType[]): number {
  const used = (slot: number): number => types.filter((type) => type.slot === slot && type.is_active).length
  return [4, 5, 6].reduce((best, slot) => (used(slot) < used(best) ? slot : best))
}

/** کد لاتین برای برنامه است و کاربر آن را نمی‌بیند. */
export function freeCode(types: readonly DimensionType[]): string {
  const taken = new Set(types.map(({ code }) => code))
  for (let number = 1; ; number += 1) if (!taken.has(`custom_${String(number)}`)) return `custom_${String(number)}`
}

/** مقدار این نوع را خود کاربر می‌سازد یا بخش دیگری از برنامه (اشخاص، صندوق، دارایی)؟ */
export const isOwn = (type: DimensionType): boolean => type.owner_module === 'ledger'

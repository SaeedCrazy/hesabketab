import { useTextOr } from './maybe-text.ts'

interface RoleLike {
  readonly code: string
  readonly name: string
}

/**
 * نام چیزهایی که API فقط کلیدشان را می‌دهد. مجوز یا ماژولی که متن ندارد با کد خودش دیده می‌شود، نه با کلید خام i18n؛ آزمون
 * کاتالوگ نمی‌گذارد چنین چیزی منتشر شود. نقش سیستمی کدش را در `name` دارد و نقش کسب‌وکار نامی که خود کاربر نوشته است.
 */
export function useNames() {
  const or = useTextOr()
  return {
    permission: (code: string): string => or(`perm.${code}`, code),
    module: (code: string): string => or(`module.${code}`, code),
    category: (code: string): string => or(`ntf.${code}`, code),
    role: (role: RoleLike): string => (role.name === role.code ? or(`role.${role.code}.name`, role.name) : role.name),
    roleText: (role: RoleLike & { readonly description: string | null }): string =>
      role.description ?? (role.name === role.code ? or(`role.${role.code}.text`, '') : ''),
  }
}

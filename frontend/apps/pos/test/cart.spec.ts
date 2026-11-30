import { toAmount } from '@hk/money'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'
import { PRODUCTS } from '../src/modules/register/catalog.ts'
import { useCartStore } from '../src/stores/cart.ts'

const product = (key: string) => {
  const p = PRODUCTS.find((x) => x.key === key)
  if (!p) throw new Error(key)
  return p
}

describe('cart store (exact decimal money, VAT truncated)', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('totals lines with exact arithmetic and truncates VAT', () => {
    const cart = useCartStore()
    cart.addProduct(product('espresso')) // 850000
    cart.addProduct(product('espresso'))
    cart.addProduct(product('lemonade')) // 780000
    cart.increment('lemonade')
    expect(cart.count).toBe(4)
    expect(cart.subtotal).toBe('3260000')
    expect(cart.vat).toBe('326000')
    expect(cart.total).toBe('3586000')
  })
  it('decrements, removes and clears', () => {
    const cart = useCartStore()
    cart.addProduct(product('latte'))
    cart.decrement('latte')
    expect(cart.lines).toHaveLength(0)
    cart.addProduct(product('latte'))
    cart.addProduct(product('croissant'))
    cart.remove('latte')
    expect(cart.lines.map((l) => l.key)).toEqual(['croissant'])
    cart.clear()
    expect(cart.subtotal).toBe('0')
  })
  it('computes change and detects a short payment', () => {
    const cart = useCartStore()
    cart.addProduct(product('cheesecake')) // 1450000 + 145000 VAT
    expect(cart.changeFor(toAmount('2000000'))).toBe('405000')
    expect(cart.changeFor(toAmount('1000000'))).toBe('-595000')
  })
})

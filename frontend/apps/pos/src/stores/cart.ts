import { moadianLine, mul, sub, sum, type Amount } from '@hk/money'
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { SAMPLE_VAT_RATE, type Product, type ProductKey } from '../modules/register/catalog.ts'

/**
 * سبد صندوق (فقط وضعیت کلاینت؛ ۰۱ §۵-۲۳-۳). در فاز ۴ با LocalStore پشتیبانی می‌شود. همهٔ حساب‌ها با @hk/money
 * (BigInt، بی float)؛ مالیات قطع می‌شود، نه گرد (RC_IITP).
 */
export interface CartLine {
  key: ProductKey
  unitPrice: Amount
  qty: number
}

export const useCartStore = defineStore('cart', () => {
  const lines = ref<CartLine[]>([])

  function addProduct(product: Product): void {
    const line = lines.value.find((l) => l.key === product.key)
    if (line) line.qty += 1
    else lines.value.push({ key: product.key, unitPrice: product.price, qty: 1 })
  }
  function increment(key: ProductKey): void {
    const line = lines.value.find((l) => l.key === key)
    if (line) line.qty += 1
  }
  function decrement(key: ProductKey): void {
    const index = lines.value.findIndex((l) => l.key === key)
    const line = lines.value[index]
    if (!line) return
    if (line.qty > 1) line.qty -= 1
    else lines.value.splice(index, 1)
  }
  function remove(key: ProductKey): void {
    lines.value = lines.value.filter((l) => l.key !== key)
  }
  function clear(): void {
    lines.value = []
  }

  const lineTotal = (line: CartLine): Amount => mul(line.unitPrice, String(line.qty), 0)
  const subtotal = computed(() => sum(lines.value.map(lineTotal)))
  // همان قاعدهٔ سطر مؤدیان: مالیات = trunc(مبلغ × نرخ / ۱۰۰)
  const tax = computed(() => moadianLine({ am: '1', fee: subtotal.value, dis: '0', vra: SAMPLE_VAT_RATE }))
  const vat = computed(() => tax.value.vam)
  const total = computed(() => tax.value.tsstam)
  const count = computed(() => lines.value.reduce((n, l) => n + l.qty, 0))
  const changeFor = (received: Amount): Amount => sub(received, total.value)

  return { lines, addProduct, increment, decrement, remove, clear, lineTotal, subtotal, vat, total, count, changeFor }
})

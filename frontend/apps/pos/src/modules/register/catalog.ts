import { toAmount, type Amount } from '@hk/money'

/**
 * کاتالوگ نمونهٔ صندوق برای اسکلت فاز ۰ (فاز ۴: کاتالوگ محلی روی LocalStore). نام کالا کلید i18n است تا متن
 * خام در کد نباشد؛ قیمت رشتهٔ دهدهی ریالی. نرخ ارزش افزوده فقط نمونه است: در فاز ۴ از snapshot بستهٔ قواعد
 * می‌آید و هیچ رقم قانونی در کد نمی‌ماند (نقشهٔ راه، تعریف «انجام‌شده»).
 */
export type Category = 'coffee' | 'cold' | 'bakery'
export type ProductKey =
  | 'espresso'
  | 'latte'
  | 'cappuccino'
  | 'americano'
  | 'icedLatte'
  | 'lemonade'
  | 'croissant'
  | 'cheesecake'

export interface Product {
  key: ProductKey
  category: Category
  price: Amount
}

export const PRODUCTS: readonly Product[] = [
  { key: 'espresso', category: 'coffee', price: toAmount('850000') },
  { key: 'latte', category: 'coffee', price: toAmount('1150000') },
  { key: 'cappuccino', category: 'coffee', price: toAmount('1100000') },
  { key: 'americano', category: 'coffee', price: toAmount('950000') },
  { key: 'icedLatte', category: 'cold', price: toAmount('1250000') },
  { key: 'lemonade', category: 'cold', price: toAmount('780000') },
  { key: 'croissant', category: 'bakery', price: toAmount('690000') },
  { key: 'cheesecake', category: 'bakery', price: toAmount('1450000') },
]

/** نمونه؛ در فاز ۴ از بستهٔ قواعد (`tax.vat.rate`) */
export const SAMPLE_VAT_RATE = '10'

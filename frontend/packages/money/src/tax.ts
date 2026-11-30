import { MoneyError, fromDec, type Amount } from './amount.ts'
import { decCmp, decDiv, decMul, decSub, parseDec, rescale, type Dec } from './decimal.ts'

const need = (label: string, v: string): Dec => {
  const d = parseDec(v)
  if (!d) throw new MoneyError('invalid', `${label} is not a decimal: ${v}`)
  return d
}

export interface ReturnShareInput {
  discountTotal: string
  soldQty: string
  prevReturnedQty: string
  returnQty: string
  unitFee: string
  vatRate: string
  minorUnit: number
}

export interface ReturnShareResult {
  discountShare: Amount
  gross: Amount
  net: Amount
  vat: Amount
}

/**
 * سهم تخفیف برگشت از فروش (05 D-C16 / CR-C25؛ `sales.return_discount_share`):
 * share = f(Qp+q) − f(Qp)، f(x) = D اگر x = Q وگرنه trunc(D·x/Q, minor)؛ gross = trunc(q·fee)؛ net = gross − share؛
 * vat = trunc(net·rate/100). بردارها: docs/design/sql/tests/pricing_returns_v1.json.
 */
export function returnDiscountShare(input: ReturnShareInput): ReturnShareResult {
  const m = input.minorUnit
  const D = need('discount_total', input.discountTotal)
  const Q = need('sold_qty', input.soldQty)
  const Qp = need('prev_returned_qty', input.prevReturnedQty)
  const q = need('return_qty', input.returnQty)
  const f = (x: Dec): Dec =>
    decCmp(x, Q) === 0 ? rescale(D, Math.max(D.s, m), 'truncate') : decDiv(decMul(D, x), Q, m, 'truncate')
  const upTo = (a: Dec, b: Dec): Dec => {
    const [x, y, s] = [
      a.n * 10n ** BigInt(Math.max(a.s, b.s) - a.s),
      b.n * 10n ** BigInt(Math.max(a.s, b.s) - b.s),
      Math.max(a.s, b.s),
    ]
    return { n: x + y, s }
  }
  const share = rescale(decSub(f(upTo(Qp, q)), f(Qp)), m, 'truncate')
  const gross = rescale(decMul(q, need('unit_fee', input.unitFee)), m, 'truncate')
  const net = decSub(gross, share)
  const vat = decDiv(decMul(net, need('vat_rate', input.vatRate)), { n: 100n, s: 0 }, m, 'truncate')
  return {
    discountShare: fromDec(share),
    gross: fromDec(gross),
    net: fromDec(rescale(net, m, 'truncate')),
    vat: fromDec(vat),
  }
}

export interface MoadianLineInput {
  /** مقدار (am) */
  am: string
  /** مبلغ واحد (fee) */
  fee: string
  /** تخفیف (dis) */
  dis: string
  /** نرخ ارزش افزوده درصد (vra) */
  vra: string
  minorUnit?: number
}

export interface MoadianLineResult {
  prdis: Amount
  adis: Amount
  vam: Amount
  tsstam: Amount
}

/**
 * حساب سطر صورتحساب مؤدیان (RC_IITP V7.8): مبلغ قبل از تخفیف و مالیات همیشه **قطع** می‌شوند، نه گرد
 * (همتای `tax.moadian_part`). بردارها: `line_math` در moadian_taxid_vectors_v1.json.
 */
export function moadianLine(input: MoadianLineInput): MoadianLineResult {
  const m = input.minorUnit ?? 0
  const prdis = rescale(decMul(need('am', input.am), need('fee', input.fee)), m, 'truncate')
  const adis = rescale(decSub(prdis, need('dis', input.dis)), m, 'truncate')
  const vam = decDiv(decMul(adis, need('vra', input.vra)), { n: 100n, s: 0 }, m, 'truncate')
  const [x, y] = [adis.n, vam.n]
  return { prdis: fromDec(prdis), adis: fromDec(adis), vam: fromDec(vam), tsstam: fromDec({ n: x + y, s: m }) }
}

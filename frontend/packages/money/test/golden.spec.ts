import { describe, expect, it } from 'vitest'
import { moadianLine, returnDiscountShare } from '../src/index.ts'
import { readGolden } from './golden.ts'

interface PricingVectors {
  version: number
  vectors: {
    id: string
    discount_total: string
    sold_qty: string
    prev_returned_qty: string
    return_qty: string
    minor_unit: number
    unit_fee: string
    vat_rate: string
    expected_discount_share: string
    expected_gross: string
    expected_net: string
    expected_vat: string
  }[]
}
interface MoadianVectors {
  line_math: {
    label: string
    am: string
    fee: string
    dis: string
    vra: string
    prdis: string
    adis: string
    vam: string
    tsstam: string
  }[]
}

const pricing = readGolden('pricing_returns_v1.json') as PricingVectors
const moadian = readGolden('moadian_taxid_vectors_v1.json') as MoadianVectors

describe('pricing_returns_v1 (parity with sales.return_discount_share)', () => {
  it.each(pricing.vectors)('$id', (v) => {
    expect(
      returnDiscountShare({
        discountTotal: v.discount_total,
        soldQty: v.sold_qty,
        prevReturnedQty: v.prev_returned_qty,
        returnQty: v.return_qty,
        unitFee: v.unit_fee,
        vatRate: v.vat_rate,
        minorUnit: v.minor_unit,
      }),
    ).toEqual({
      discountShare: v.expected_discount_share,
      gross: v.expected_gross,
      net: v.expected_net,
      vat: v.expected_vat,
    })
  })
})

describe('moadian line math (truncate, never round)', () => {
  it.each(moadian.line_math)('$label', (v) => {
    expect(moadianLine({ am: v.am, fee: v.fee, dis: v.dis, vra: v.vra })).toEqual({
      prdis: v.prdis,
      adis: v.adis,
      vam: v.vam,
      tsstam: v.tsstam,
    })
  })
})

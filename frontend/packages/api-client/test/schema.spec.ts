import { readFile } from 'node:fs/promises'
import { describe, expect, expectTypeOf, it } from 'vitest'
import type { Amount as MoneyAmount } from '../../money/src/amount.ts'
import type { IsoDate as JalaliDate } from '../../jalali/src/index.ts'
import { DOCUMENT, TARGET, currentSchema, renderSchema } from '../scripts/schema.ts'
import {
  OPERATIONS,
  createHkClient,
  uuid7,
  type Amount,
  type HkClient,
  type IsoDate,
  type Uuid,
  type components,
} from '../src/index.ts'

interface Operation {
  readonly operationId: string
  readonly 'x-hk-idempotency'?: string
}

// The whole contract is rendered and formatted again: about two seconds, and more on a loaded machine.
const RENDER = { timeout: 60_000 }

describe('generated files', () => {
  it('are current (run `hk codegen all`)', RENDER, async () => {
    expect(await readFile(TARGET, 'utf8')).toBe(await currentSchema())
  })
  it('know every operation of the contract with its idempotency policy', async () => {
    const document = JSON.parse(await readFile(DOCUMENT, 'utf8')) as {
      paths: Record<string, Record<string, Operation>>
    }
    const expected = Object.entries(document.paths).flatMap(([path, item]) =>
      Object.entries(item).map(([method, operation]) => [
        operation.operationId,
        { method: method.toUpperCase(), path, idempotency: operation['x-hk-idempotency'] ?? 'none' },
      ]),
    )
    expect(OPERATIONS).toEqual(Object.fromEntries(expected))
  })
})

describe('branded types', () => {
  it('replace the string types of the contract', RENDER, async () => {
    const property = (schema: object) => ({ type: 'object', properties: { value: schema }, required: ['value'] })
    const schemas = {
      A: property({ type: 'string', format: 'decimal', 'x-hk-type': 'amount' }),
      Q: property({ type: 'string', format: 'decimal', 'x-hk-type': 'qty' }),
      R: property({ type: 'string', format: 'decimal', 'x-hk-type': 'rate' }),
      D: property({ type: 'string', format: 'date' }),
      T: property({ type: 'string', format: 'date-time' }),
      U: property({ anyOf: [{ type: 'string', format: 'uuid' }, { type: 'null' }] }),
      S: property({ type: 'string' }),
      N: property({ type: 'integer', format: 'date' }),
    }
    const text = await renderSchema(
      JSON.stringify({ openapi: '3.1.0', info: { title: 't', version: '1' }, paths: {}, components: { schemas } }),
    )
    expect(text).toContain("import type { Amount, IsoDate, IsoDateTime, Qty, Rate, Uuid } from '../brands.ts'")
    const values = [...text.matchAll(/^ +value: (.+)$/gm)].map((match) => match[1])
    expect(values).toEqual(['Amount', 'IsoDate', 'number', 'Qty', 'Rate', 'string', 'IsoDateTime', 'Uuid | null'])
  })
  it('are the types of @hk/money and @hk/jalali, and never plain text', () => {
    expectTypeOf<Amount>().toEqualTypeOf<MoneyAmount>()
    expectTypeOf<IsoDate>().toEqualTypeOf<JalaliDate>()
    expectTypeOf<string>().not.toExtend<Amount>()
    expectTypeOf<number>().not.toExtend<Amount>()
  })
  it('reach the caller of a real operation', async () => {
    const client = createHkClient({
      client: { app: 'web', version: '1.0.0' },
      baseUrl: 'https://acme.example',
      fetch: (request) => Promise.resolve(Response.json({ url: request.url })),
    })
    const { data } = await client.GET('/api/v1/meta/errors/{code}', { params: { path: { code: 'core.x' } } })
    expect(data).toEqual({ url: 'https://acme.example/api/v1/meta/errors/core.x' })
    expectTypeOf(data).toEqualTypeOf<components['schemas']['ErrorEntry']>()
  })
  it('keep their brand in an answer and are asked for in a request', () => {
    const client = {} as HkClient
    const read = () => client.GET('/api/v1/me/companies')
    expectTypeOf(read)
      .returns.resolves.toHaveProperty('data')
      .toHaveProperty('data')
      .items.toHaveProperty('id')
      .toEqualTypeOf<Uuid>()
    const leave = () => client.POST('/api/v1/auth/logout')
    expectTypeOf(leave).returns.resolves.toHaveProperty('data').toEqualTypeOf<undefined>()
    const file = (id: Uuid) =>
      client.GET('/api/v1/core/exports/{id}/download', { params: { path: { id } }, parseAs: 'blob' })
    expectTypeOf(file).returns.resolves.toHaveProperty('data').toEqualTypeOf<Blob>()
    const first = (key: Uuid, body: components['schemas']['SettingIn']) =>
      client.PUT('/api/v1/core/settings/{key}', {
        params: { path: { key }, header: { 'If-None-Match': '*' } },
        body,
      })
    // @ts-expect-error نسخهٔ ردیف در If-Match لازم است
    const stale = () => client.PATCH('/api/v1/me', { body: {} })
    // @ts-expect-error شناسه رشتهٔ دلخواه نیست
    const plain = () => client.GET('/api/v1/core/roles/{id}', { params: { path: { id: 'x' } } })
    expect([read, leave, file, first, stale, plain]).toHaveLength(6)
  })
})

describe('uuid7', () => {
  it('starts with the time, so later keys sort after earlier ones', () => {
    const vector = Date.parse('2022-02-22T14:22:22.000-05:00') // RFC 9562 پیوست A.6
    const early = uuid7(vector)
    expect(early.slice(0, 15)).toBe('017f22e2-79b0-7')
    expect(early < uuid7(vector + 1)).toBe(true)
    expect(new Set(Array.from({ length: 1000 }, () => uuid7(0))).size).toBe(1000)
  })
})

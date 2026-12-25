import { describe, expect, it } from 'vitest'
import { access, aMe, aPage, FakeServer, problem } from '../src/index.ts'

const get = (path: string) => new Request(`https://a.test/api/v1${path}`)

describe('fake server', () => {
  it('answers by route, keeps the calls and lets the last definition win', async () => {
    const server = new FakeServer()
      .on('GET /core/roles/:id', { id: 'old' })
      .on('GET /core/roles/:id', (call) => ({ id: call.params['id'] }))
      .on('DELETE /core/roles/:id', null)
    expect(await (await server.fetch(get('/core/roles/7?limit=1'))).json()).toEqual({ id: '7' })
    expect(server.calls[0]?.query.get('limit')).toBe('1')
    const gone = await server.fetch(new Request('https://a.test/api/v1/core/roles/7', { method: 'DELETE' }))
    expect(gone.status).toBe(204)
    expect(server.called('DELETE /core/roles/7')).toHaveLength(1)
  })

  it('breaks the test on a request nobody described', async () => {
    await expect(new FakeServer().fetch(get('/me'))).rejects.toThrow('no fake answer for GET /me')
  })

  it('answers problems like the API', async () => {
    const response = problem(409, 'core.setup.required', { params: { tasks: [] } }, { 'Retry-After': '2' })
    expect(response.headers.get('Content-Type')).toBe('application/problem+json')
    expect(response.headers.get('Retry-After')).toBe('2')
    expect(await response.json()).toMatchObject({ code: 'core.setup.required', params: { tasks: [] } })
  })

  it('falls back to the answers of another server', async () => {
    const usual = new FakeServer().on('GET /me', aMe()).on('GET /me/tenants', aPage([]))
    const server = new FakeServer().on('GET /me', aMe({ display_name: 'خودم' })).fallback(usual)
    expect(await (await server.fetch(get('/me'))).json()).toMatchObject({ display_name: 'خودم', locale: 'fa-IR' })
    expect(await (await server.fetch(get('/me/tenants'))).json()).toMatchObject({ data: [] })
  })

  it('makes pages', () => {
    expect(aPage([1], 'next').page).toEqual({ next_cursor: 'next', has_more: true, limit: 50 })
    expect(access({ a: [{ company_ids: [] }] }).permissions).toEqual([
      { permission: 'a', limits: [{ company_ids: [] }] },
    ])
  })
})

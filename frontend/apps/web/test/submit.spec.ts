import { HkProblem } from '@hk/api-client'
import { useSession } from '@hk/auth'
import { problem } from '@hk/test-utils'
import { clearToasts, toasts } from '@hk/ui'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { useDraft } from '../src/composables/draft.ts'
import { useSubmit } from '../src/composables/submit.ts'
import { createTestApp, type TestApp } from './support/app.ts'

const refused = async (status: number, code: string, extra = {}) => HkProblem.from(problem(status, code, extra))

let host: VueWrapper | undefined
async function setup<T>(use: () => T): Promise<{ made: T; app: TestApp }> {
  const app = await createTestApp()
  let made: T | undefined
  host = mount(
    {
      setup() {
        made = use()
        return () => null
      },
    },
    { global: { plugins: app.plugins } },
  )
  return { made: made as T, app }
}
afterEach(() => {
  host?.unmount()
  clearToasts()
  vi.useRealTimers()
})

describe('useSubmit (INV-IDEM-01)', () => {
  it('a double click sends one request and calls done once', async () => {
    let answer: (value: string) => void = () => undefined
    const send = vi.fn<(key: string, name: string) => Promise<string>>()
    send.mockImplementation(() => new Promise((resolve) => (answer = resolve)))
    const done = vi.fn()
    const { made } = await setup(() => useSubmit(send, done))
    const first = made.submit('الف')
    expect(made.pending.value).toBe(true)
    expect(await made.submit('الف')).toBe(false)
    answer('ok')
    expect(await first).toBe(true)
    expect(send).toHaveBeenCalledTimes(1)
    expect(done).toHaveBeenCalledExactlyOnceWith('ok')
    expect(made.pending.value).toBe(false)
  })

  it('keeps the key through every failure and takes a new one only after the work is done', async () => {
    const keys: string[] = []
    const answers: (Error | null)[] = [
      new TypeError('connection lost'),
      await refused(503, 'http.503'),
      await refused(409, 'core.idempotency.in_progress'),
      await refused(422, 'core.validation.failed'),
      await refused(403, 'core.permission.denied'),
      await refused(429, 'core.rate_limit.exceeded'),
      null,
      null,
    ]
    const { made } = await setup(() =>
      useSubmit((key: string) => {
        keys.push(key)
        const next = answers.shift()
        return next instanceof Error ? Promise.reject(next) : Promise.resolve('ok')
      }),
    )
    const results: boolean[] = []
    for (let i = 0; i < 8; i += 1) results.push(await made.submit())
    expect(results).toEqual([false, false, false, false, false, false, true, true])
    // پس از یک پاسخ گم‌شده، رد شدن تلاش بعدی دربارهٔ تلاش نخست چیزی نمی‌گوید؛ کلید تازه همان کار را دوباره می‌کرد
    expect(new Set(keys.slice(0, 7)).size).toBe(1)
    expect(keys[7]).not.toBe(keys[6]) // کار تازه
    expect(made.problem.value).toBeNull()
  })

  it('a form changed after a lost answer keeps the key; "already done" ends that key and reads the lists again', async () => {
    const keys: string[] = []
    const answers: (Error | null)[] = [
      new TypeError('connection lost'),
      await refused(422, 'core.idempotency.key_reused'),
      null,
    ]
    let name = 'الف'
    const sent: string[] = []
    const { made, app } = await setup(() =>
      useSubmit((key: string) => {
        keys.push(key)
        sent.push(name)
        const next = answers.shift()
        return next instanceof Error ? Promise.reject(next) : Promise.resolve('ok')
      }),
    )
    const reread = vi.spyOn(app.queries, 'invalidateQueries')
    await made.submit()
    name = 'ب'
    expect(await made.submit()).toBe(false)
    expect(keys[1]).toBe(keys[0]) // پس سرور می‌تواند بگوید که کار پیشین ثبت شده بود
    expect(reread).toHaveBeenCalled()
    expect(made.problem.value).toBeInstanceOf(HkProblem)
    expect(await made.submit()).toBe(true)
    expect(keys[2]).not.toBe(keys[1])
    expect(sent).toEqual(['الف', 'ب', 'ب'])
  })

  it('the buttons of a list have a key per row, also when a row in between succeeds', async () => {
    const keys: Record<string, string[]> = {}
    const lost = new Set(['a'])
    const { made } = await setup(() =>
      useSubmit((key: string, row: string) => {
        ;(keys[row] ??= []).push(key)
        return lost.delete(row) ? Promise.reject(new TypeError('connection lost')) : Promise.resolve('ok')
      }),
    )
    await made.submit('a')
    await made.submit('b')
    await made.submit('a')
    expect(keys.a?.[1]).toBe(keys.a?.[0])
    expect(keys.b?.[0]).not.toBe(keys.a?.[0])
  })

  it('a dialog closed while the server is slow never closes the next one, but the user hears the end', async () => {
    const settle: { resolve: (value: string) => void; reject: (error: Error) => void }[] = []
    const done = vi.fn()
    const { made } = await setup(() =>
      useSubmit(() => new Promise<string>((resolve, reject) => void settle.push({ resolve, reject })), done),
    )
    const first = made.submit()
    made.reset() // پنجره بسته شد
    expect(made.pending.value).toBe(false)
    const second = made.submit() // پنجرهٔ بعدی
    settle[0]?.resolve('first')
    await first
    expect(done).not.toHaveBeenCalled()
    expect(made.pending.value).toBe(true)
    settle[1]?.resolve('second')
    expect(await second).toBe(true)
    expect(done).toHaveBeenCalledExactlyOnceWith('second')
    expect(toasts.map(({ message }) => message)).toEqual([
      'کاری که رها کردید هنوز تمام نشده است؛ نتیجه‌اش همین‌جا نوشته می‌شود.',
      'کاری که رها کرده بودید انجام شد.',
    ])
    const third = made.submit()
    made.reset()
    settle[2]?.reject(await refused(422, 'core.validation.failed'))
    await third
    expect(made.problem.value).toBeNull()
    expect(toasts.map(({ message }) => message).at(-1)).toBe('کاری که رها کرده بودید انجام نشد.')
  })

  it('a taken code is shown at the field of the code', async () => {
    const failure = await refused(409, 'core.company.code_taken')
    const { made } = await setup(() => useSubmit(() => Promise.reject(failure)))
    await made.submit()
    expect(made.errorAt('/code')).toBe('شرکت دیگری همین کد را دارد. کد دیگری بنویسید.')
    expect(made.errorAt('/name')).toBeNull()
  })

  it('gives each field its own server error, also for a value inside it', async () => {
    const errors = [
      { pointer: '/name', code: 'x', detail: 'نام کوتاه است' },
      { pointer: '/steps/0/role_id', code: 'x', detail: 'نقش نیست' },
    ]
    const failure = await refused(422, 'core.validation.failed', { errors })
    const { made } = await setup(() => useSubmit(() => Promise.reject(failure)))
    await made.submit()
    expect(made.errorAt('/name')).toBe('نام کوتاه است')
    expect(made.errorAt('/steps')).toBe('نقش نیست')
    expect(made.errorAt('/nam')).toBeNull()
    made.clear()
    expect(made.errorAt('/name')).toBeNull()
  })

  it('says a slow server is slow, and reads the session again when the business just became read-only', async () => {
    vi.useFakeTimers()
    const failure = await refused(423, 'core.tenant.read_only')
    let fail: (error: Error) => void = () => undefined
    const { made, app } = await setup(() => useSubmit(() => new Promise((_, reject) => (fail = reject))))
    const before = app.server.called('GET /me').length
    const running = made.submit()
    expect(made.slow.value).toBe(false)
    vi.advanceTimersByTime(6000)
    expect(made.slow.value).toBe(true)
    fail(failure)
    await running
    expect(made.slow.value).toBe(false)
    await useSession().load()
    expect(app.server.called('GET /me')).toHaveLength(before + 1)
  })
})

describe('useDraft', () => {
  interface Row {
    row_version: number
    name: string
  }
  const start = async (row: Row | undefined) => {
    const { ref, nextTick } = await import('vue')
    const source = ref(row)
    const { made } = await setup(() =>
      useDraft<Row, { name: string }>(
        () => source.value,
        { name: '' },
        ({ name }) => ({ name }),
      ),
    )
    return { draft: made, source, tick: nextTick }
  }

  it('follows the server while untouched and keeps what the user typed on its own version', async () => {
    const { draft, source, tick } = await start(undefined)
    source.value = { row_version: 1, name: 'الف' }
    await tick()
    expect(draft.form.value).toEqual({ name: 'الف' })
    source.value = { row_version: 2, name: 'ب' }
    await tick()
    expect(draft.base.value?.row_version).toBe(2)
    draft.form.value.name = 'نوشتهٔ من'
    source.value = { row_version: 3, name: 'نوشتهٔ دیگری' }
    await tick()
    expect(draft.form.value.name).toBe('نوشتهٔ من')
    expect(draft.dirty.value).toBe(true)
    expect(draft.base.value?.row_version).toBe(2) // پس سرور ۴۱۲ می‌دهد
    draft.take({ row_version: 3, name: 'نوشتهٔ دیگری' })
    expect(draft.dirty.value).toBe(false)
  })

  it('takes over my own save of the other form, but never hides the change of somebody else', async () => {
    const mine = await start({ row_version: 1, name: 'الف' })
    mine.draft.form.value.name = 'نیمه‌کاره'
    mine.draft.rebase({ row_version: 2, name: 'الف' }, { row_version: 1, name: 'الف' })
    expect(mine.draft.base.value?.row_version).toBe(2)
    expect(mine.draft.form.value.name).toBe('نیمه‌کاره')
    // فرم دیگر روی نسخهٔ ۳ ذخیره شده، ولی این فرم هنوز روی ۲ است: تغییر ۲ به ۳ کار کس دیگری بوده
    mine.draft.rebase({ row_version: 4, name: 'الف' }, { row_version: 3, name: 'ب' })
    expect(mine.draft.base.value?.row_version).toBe(2)
    mine.draft.rebase({ row_version: 5, name: 'الف' }, undefined)
    expect(mine.draft.base.value?.row_version).toBe(2)
  })
})

import { HkProblem } from '@hk/api-client'
import { createHkI18n } from '@hk/i18n'
import { problem } from '@hk/test-utils'
import { flushPromises, mount } from '@vue/test-utils'
import { readFileSync } from 'node:fs'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, effectScope, h, nextTick, ref, shallowRef } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useNavigation } from '../src/app/arrival.ts'
import { focusFieldError, focusFirstInvalid, followForms } from '../src/app/forms.ts'
import type { Loadable } from '../src/app/queries.ts'
import StartingPage from '../src/app/StartingPage.vue'
import QueryState from '../src/components/QueryState.vue'
import { useStepFocus } from '../src/composables/step-focus.ts'
import { open } from './support/app.ts'

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn()
})
afterEach(() => {
  document.body.innerHTML = ''
  vi.useRealTimers()
})
const focused = (): string => document.activeElement?.id ?? ''

describe('before the first page (WCAG 4.1.3)', () => {
  it('index.html shows the same words as the app until it arrives', () => {
    const html = new DOMParser().parseFromString(readFileSync('index.html', 'utf8'), 'text/html')
    const page = mount(StartingPage, { global: { plugins: [createHkI18n()] } })
    const still = html.querySelector('#app > [role="status"]')
    expect([...(still?.querySelectorAll('p') ?? [])].map((line) => line.textContent)).toEqual(
      page.findAll('p').map((line) => line.text()),
    )
    expect(still?.className).toBe(page.get('[role="status"]').attributes('class'))
    page.unmount()
  })
  it('says after a while that the network is slow', async () => {
    vi.useFakeTimers()
    const page = mount(StartingPage, { global: { plugins: [createHkI18n()] } })
    const before = page.text()
    vi.advanceTimersByTime(6000)
    await nextTick()
    expect(page.text()).not.toBe(before)
    page.unmount()
  })
})

describe('from one page to the next (WCAG 2.4.3, 4.1.3)', () => {
  async function setup() {
    document.body.innerHTML =
      '<nav><a id="link" href="#">پیوند</a></nav><main id="main"><button id="inside">کار</button></main>'
    let load: () => void = () => undefined
    const slowPage = () =>
      new Promise<object>((resolve) => {
        load = () => {
          resolve({ render: () => null })
        }
      })
    const routes = [
      { path: '/', component: { render: () => null } },
      { path: '/fast', component: { render: () => null } },
      { path: '/slow', component: slowPage },
    ]
    const router = createRouter({ history: createMemoryHistory(), routes })
    const scope = effectScope()
    const navigation = scope.run(() => useNavigation(router, () => `عنوان ${router.currentRoute.value.path}`))
    if (navigation === undefined) throw new Error('no scope')
    await router.push('/')
    navigation.arrived()
    await nextTick()
    return {
      router,
      navigation,
      stop: () => {
        scope.stop()
      },
      finish: () => {
        load()
      },
    }
  }
  it('the first page is announced by the browser itself; the next one by its title, with the focus in main', async () => {
    const { router, navigation } = await setup()
    expect(navigation.announced.value).toBe('')
    expect(focused()).toBe('')
    document.querySelector<HTMLElement>('#link')?.focus()
    await router.push('/fast')
    navigation.arrived()
    await nextTick()
    expect(navigation.announced.value).toBe('عنوان /fast')
    expect(focused()).toBe('main')
  })
  it('a query parameter is not a new page, and a page that already took the focus keeps it', async () => {
    const { router, navigation } = await setup()
    document.querySelector<HTMLElement>('#link')?.focus()
    await router.push('/?tab=2')
    navigation.arrived()
    await nextTick()
    expect(focused()).toBe('link')
    await router.push('/fast')
    document.querySelector<HTMLElement>('#inside')?.focus()
    navigation.arrived()
    await nextTick()
    expect(focused()).toBe('inside')
  })
  it('a page whose file is slow says so from 0.3 s on, and a quick one never flashes a bar', async () => {
    vi.useFakeTimers()
    const { router, navigation, finish, stop } = await setup()
    await router.push('/fast')
    vi.advanceTimersByTime(1000)
    expect(navigation.opening.value).toBeNull()
    const going = router.push('/slow')
    await vi.advanceTimersByTimeAsync(400)
    expect(navigation.opening.value).toBe('/slow')
    expect(navigation.slow.value).toBe(false)
    await vi.advanceTimersByTimeAsync(6000)
    expect(navigation.slow.value).toBe(true)
    finish()
    await going
    expect([navigation.opening.value, navigation.slow.value]).toEqual([null, false])
    stop()
  })
})

describe('a form that was not saved (WCAG 3.3.1)', () => {
  const FORM = `
    <form id="form">
      <input id="good" /><input id="off" aria-invalid="true" disabled /><input id="bad" aria-invalid="true" />
      <button id="send">ذخیره</button>
    </form>
    <button id="elsewhere">جای دیگر</button>`
  const submit = () => document.querySelector('#form')?.dispatchEvent(new Event('submit', { bubbles: true }))
  const refused = () => HkProblem.from(problem(422, 'core.validation.failed'))

  it('goes to the first wrong field that can be changed', async () => {
    document.body.innerHTML = FORM
    const stop = followForms()
    document.querySelector<HTMLElement>('#send')?.focus()
    submit()
    await nextTick()
    expect(focused()).toBe('bad')
    stop()
    document.querySelector<HTMLElement>('#send')?.focus()
    submit()
    await nextTick()
    expect(focused()).toBe('send')
    document.querySelector('#bad')?.removeAttribute('aria-invalid')
    expect(focusFirstInvalid(document)).toBe(false)
  })
  it('does the same for the error of the server, but never pulls the user back from another place', async () => {
    document.body.innerHTML = FORM
    const stop = followForms()
    document.querySelector('#bad')?.removeAttribute('aria-invalid')
    document.querySelector<HTMLElement>('#send')?.focus()
    submit()
    await nextTick()
    document.querySelector('#bad')?.setAttribute('aria-invalid', 'true')
    document.querySelector<HTMLElement>('#elsewhere')?.focus()
    focusFieldError(await refused())
    await nextTick()
    expect(focused()).toBe('elsewhere')
    document.querySelector<HTMLElement>('#send')?.focus()
    focusFieldError(new TypeError('network'))
    await nextTick()
    expect(focused()).toBe('send')
    focusFieldError(await refused())
    await nextTick()
    expect(focused()).toBe('bad')
    stop()
  })
  it('the next step of a form gets the focus, the first load does not', async () => {
    const step = ref(1)
    const Steps = defineComponent({
      setup() {
        const root = ref<HTMLElement | null>(null)
        useStepFocus(root, () => step.value)
        return () => h('div', { ref: root }, [h('input', { id: `step-${String(step.value)}`, key: step.value })])
      },
    })
    const page = mount(Steps, { attachTo: document.body })
    await flushPromises()
    expect(focused()).toBe('')
    step.value = 2
    await flushPromises()
    expect(focused()).toBe('step-2')
    page.unmount()
  })
})

describe('QueryState', () => {
  const query = () => {
    const data = shallowRef<unknown>()
    const error = shallowRef<unknown>(null)
    const moreFailed = ref(false)
    const [refetch, more] = [vi.fn(() => Promise.resolve()), vi.fn()]
    const loadable = { data, error, moreFailed, more, refetch, isPending: ref(true) }
    return { ...loadable, loadable: loadable as unknown as Loadable }
  }
  const Page = (loadable: Loadable) =>
    defineComponent({ render: () => h(QueryState, { query: loadable }, () => h('input', { id: 'typed' })) })

  it('waits, then says why nothing came and lets the user try again', async () => {
    const one = query()
    const { view, press, text } = await open(Page(one.loadable))
    expect(view.find('[role="status"]').exists()).toBe(true)
    one.isPending.value = false
    one.error.value = await HkProblem.from(problem(503, 'core.internal.unavailable'))
    await nextTick()
    expect(view.find('#typed').exists()).toBe(false)
    expect(text()).toContain('تلاش دوباره')
    await press('تلاش دوباره')
    expect(one.refetch).toHaveBeenCalledOnce()
  })
  it('a failed reread keeps the content, what the user typed in it and the focus', async () => {
    const one = query()
    one.isPending.value = false
    one.data.value = { some: 'thing' }
    const { view, press } = await open(Page(one.loadable))
    const field = view.get<HTMLInputElement>('#typed')
    await field.setValue('نیمه‌کاره')
    field.element.focus()
    one.error.value = new TypeError('network')
    await nextTick()
    expect(view.get<HTMLInputElement>('#typed').element).toBe(field.element) // همان عنصر، نه یکی تازه
    expect(field.element.value).toBe('نیمه‌کاره')
    expect(focused()).toBe('typed')
    expect(view.find('[role="status"], [role="alert"]').exists()).toBe(true)
    await press('تلاش دوباره')
    expect(one.refetch).toHaveBeenCalledOnce()
    expect(one.more).not.toHaveBeenCalled()
  })
  it('a next page that did not come asks for that page again, not for the whole list', async () => {
    const one = query()
    one.isPending.value = false
    one.data.value = ['ردیف']
    one.error.value = new TypeError('network')
    one.moreFailed.value = true
    const { view, press } = await open(Page(one.loadable))
    expect(view.find('#typed').exists()).toBe(true)
    await press('تلاش دوباره')
    expect(one.more).toHaveBeenCalledOnce()
    expect(one.refetch).not.toHaveBeenCalled()
  })
})

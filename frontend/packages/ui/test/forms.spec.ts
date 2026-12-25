import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick, ref, type Component } from 'vue'
import {
  HkAlert,
  HkCheckbox,
  HkCombobox,
  HkDataTable,
  HkFormField,
  HkModal,
  HkSelect,
  HkTable,
  HkTextarea,
} from '../src/index.ts'

afterEach(() => {
  document.body.innerHTML = ''
  document.body.className = ''
})

const ACCOUNTS = [
  { value: 'cash', label: '۱۱۰۱ صندوق' },
  { value: 'bank', label: '۱۱۰۲ بانک', search: 'ملت' },
  { value: 'kala', label: '۱۴۰۱ موجودی کالا' },
] as const
type Account = (typeof ACCOUNTS)[number]['value']

function combobox(value: Account | null = null, options: readonly { value: Account; label: string }[] = ACCOUNTS) {
  const model = ref<Account | null>(value)
  const w = mount(
    defineComponent({
      setup: () => () =>
        h(HkCombobox as Component, {
          options,
          modelValue: model.value,
          'onUpdate:modelValue': (next: Account | null) => (model.value = next),
        }),
    }),
    { attachTo: document.body },
  )
  const input = w.get<HTMLInputElement>('input')
  return { w, model, input, shown: () => w.findAll('[role="option"]').map((o) => o.text()) }
}

describe('HkCombobox', () => {
  it('finds with Latin, Persian and Arabic digits and letters, and picks with the keyboard', async () => {
    const { w, model, input, shown } = combobox()
    expect(input.attributes('aria-expanded')).toBe('false')
    for (const typed of ['1401', '۱۴۰۱', '١٤٠١', 'كالا']) {
      await input.setValue(typed)
      expect(shown(), typed).toEqual(['۱۴۰۱ موجودی کالا'])
    }
    await input.trigger('keydown', { key: 'Enter' })
    expect(model.value).toBe('kala')
    expect(input.element.value).toBe('۱۴۰۱ موجودی کالا')
    expect(input.attributes('aria-expanded')).toBe('false')
    w.unmount()
  })

  it('opens at the chosen option, moves with the arrows and points a screen reader at it', async () => {
    const { w, model, input } = combobox('bank')
    expect(input.element.value).toBe('۱۱۰۲ بانک')
    await input.trigger('keydown', { key: 'ArrowDown' })
    const active = () => document.getElementById(input.attributes('aria-activedescendant') ?? '')?.textContent.trim()
    expect(active()).toBe('۱۱۰۲ بانک')
    await input.trigger('keydown', { key: 'ArrowDown' })
    await input.trigger('keydown', { key: 'ArrowDown' })
    expect(active()).toBe('۱۴۰۱ موجودی کالا')
    for (let i = 0; i < 4; i += 1) await input.trigger('keydown', { key: 'ArrowUp' })
    expect(active()).toBe('۱۱۰۱ صندوق')
    await input.trigger('keydown', { key: 'Enter' })
    expect(model.value).toBe('cash')
    w.unmount()
  })

  it('searches the extra words, says when nothing matches and never chooses free text', async () => {
    const { w, model, input, shown } = combobox('cash')
    await input.setValue('ملت')
    expect(shown()).toEqual(['۱۱۰۲ بانک'])
    await input.setValue('چیزی که نیست')
    expect(shown()).toEqual([])
    expect(w.get('[role="status"]').text()).toBe('چیزی پیدا نشد.')
    await input.trigger('keydown', { key: 'Enter' })
    expect(model.value).toBe('cash')
    await input.trigger('blur')
    expect(input.element.value).toBe('۱۱۰۱ صندوق')
    w.unmount()
  })

  it('is emptied by clearing the text and is chosen with the mouse', async () => {
    const { w, model, input } = combobox('cash')
    await input.setValue('')
    await input.trigger('blur')
    expect(model.value).toBeNull()
    await input.trigger('click')
    const second = w.findAll('[role="option"]')[1]
    await second?.trigger('mousemove')
    await second?.trigger('mousedown')
    expect(model.value).toBe('bank')
    w.unmount()
  })

  it('shows the first 50 of a long list and says there are more', async () => {
    const many = Array.from({ length: 53 }, (_, i) => ({ value: `a${i.toString()}`, label: `حساب ${i.toString()}` }))
    const w = mount(HkCombobox as Component, { props: { options: many, modelValue: null }, attachTo: document.body })
    await w.get('input').trigger('click')
    expect(w.findAll('[role="option"]')).toHaveLength(50)
    expect(w.text()).toContain('گزینه‌های بیشتری هست')
    w.unmount()
  })

  it('stays closed when disabled and carries the field label, hint and error', async () => {
    const w = mount(HkFormField, {
      props: { label: 'حساب', error: 'یک حساب انتخاب کنید', required: true },
      slots: { default: () => h(HkCombobox as Component, { options: ACCOUNTS, modelValue: null, disabled: true }) },
    })
    const input = w.get('input')
    expect(w.get('label').attributes('for')).toBe(input.attributes('id'))
    expect(input.attributes('aria-invalid')).toBe('true')
    expect(input.attributes('aria-required')).toBe('true')
    await input.trigger('keydown', { key: 'ArrowDown' })
    expect(input.attributes('aria-expanded')).toBe('false')
  })
})

describe('HkModal stack', () => {
  const two = (over: { first: boolean; second: boolean }, persistent = false) =>
    mount(
      defineComponent({
        setup: () => () => [
          h(
            HkModal,
            { open: over.first, title: 'فرم', persistent, 'onUpdate:open': (v: boolean) => (over.first = v) },
            { default: () => [h('input', { id: 'typed' }), h(HkCombobox as Component, { options: ACCOUNTS })] },
          ),
          h(
            HkModal,
            { open: over.second, title: 'ورود', 'onUpdate:open': (v: boolean) => (over.second = v) },
            { default: () => h('p', 'متن') },
          ),
        ],
      }),
      { attachTo: document.body },
    )
  const press = async (key: string, on: EventTarget = document, init: KeyboardEventInit = {}) => {
    on.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init }))
    await flushPromises()
  }

  it('starts at the first field; Esc and Tab only reach the window on top', async () => {
    const over = ref({ first: true, second: false })
    const w = two(over.value)
    await flushPromises()
    expect(document.activeElement?.id).toBe('typed')
    expect(document.body.classList.contains('overflow-hidden')).toBe(true)
    over.value.second = true
    await flushPromises()
    const [form, signIn] = document.querySelectorAll('[role="dialog"]')
    await press('Tab')
    expect(signIn?.contains(document.activeElement)).toBe(true)
    await press('Escape')
    expect(over.value).toEqual({ first: true, second: false })
    expect(form?.contains(document.activeElement)).toBe(true)
    expect(document.body.classList.contains('overflow-hidden')).toBe(true)
    await press('Escape')
    expect(over.value.first).toBe(false)
    expect(document.body.classList.contains('overflow-hidden')).toBe(false)
    w.unmount()
  })

  it('keeps Tab and Shift+Tab inside', async () => {
    const over = ref({ first: true, second: false })
    const w = two(over.value)
    await flushPromises()
    const inside = Array.from(document.querySelectorAll<HTMLElement>('[role="dialog"] button, [role="dialog"] input'))
    inside.at(-1)?.focus()
    await press('Tab')
    expect(document.activeElement).toBe(inside[0])
    await press('Tab', document, { shiftKey: true })
    expect(document.activeElement).toBe(inside.at(-1))
    w.unmount()
  })

  it('a list inside the window takes Esc for itself, and a persistent window ignores it', async () => {
    const over = ref({ first: true, second: false })
    const w = two(over.value, true)
    await flushPromises()
    const list = document.querySelector<HTMLElement>('[role="combobox"]')
    await press('ArrowDown', list ?? document)
    expect(list?.getAttribute('aria-expanded')).toBe('true')
    await press('Escape', list ?? document)
    expect(list?.getAttribute('aria-expanded')).toBe('false')
    expect(over.value.first).toBe(true)
    await press('Escape')
    expect(over.value.first).toBe(true)
    w.unmount()
  })
})

describe('HkAlert, HkCheckbox and HkTextarea', () => {
  it('reads errors at once, others politely, and stays silent when it was there from the start', () => {
    expect(mount(HkAlert, { props: { tone: 'danger' } }).attributes('role')).toBe('alert')
    expect(mount(HkAlert, { props: { tone: 'warning', title: 'توجه' } }).attributes('role')).toBe('status')
    expect(mount(HkAlert, { props: { live: false } }).attributes('role')).toBeUndefined()
    expect(mount(HkAlert, { props: { title: 'توجه' }, slots: { default: 'متن' } }).text()).toBe('توجهمتن')
  })
  it('a checkbox is named by its label and described by its hint', async () => {
    const onUpdate = vi.fn()
    const w = mount(HkCheckbox, {
      props: { label: 'فعال', hint: 'توضیح', modelValue: false, 'onUpdate:modelValue': onUpdate },
    })
    const input = w.get('input')
    expect(w.get('label').attributes('for')).toBe(input.attributes('id'))
    expect(w.get(`[id="${input.attributes('aria-describedby') ?? ''}"]`).text()).toBe('توضیح')
    await input.setValue(true)
    expect(onUpdate).toHaveBeenCalledWith(true)
    const hidden = mount(HkCheckbox, { props: { label: 'فعال', labelHidden: true, disabled: true } })
    expect(hidden.get('label').element.parentElement?.className).toContain('sr-only')
    expect(hidden.get('input').attributes('disabled')).toBeDefined()
  })
  it('a text area shares the field wiring and is right to left by its content', async () => {
    const onUpdate = vi.fn()
    const w = mount(HkFormField, {
      props: { label: 'دلیل', error: 'لازم است', required: true },
      slots: {
        default: () => h(HkTextarea as Component, { modelValue: '', 'onUpdate:modelValue': onUpdate, rows: 5 }),
      },
    })
    const area = w.get('textarea')
    expect(area.attributes()).toMatchObject({ dir: 'auto', rows: '5', 'aria-invalid': 'true', 'aria-required': 'true' })
    await area.setValue('چون لازم بود')
    expect(onUpdate).toHaveBeenCalledWith('چون لازم بود')
    expect(
      mount(HkTextarea, { props: { invalid: true } })
        .get('textarea')
        .classes(),
    ).toContain('field-invalid')
  })
  it('a select passes disabled through and hides its arrow from a screen reader', () => {
    const w = mount(HkSelect<'a'>, {
      props: { modelValue: 'a', options: [{ value: 'a', label: 'الف' }] },
      attrs: { disabled: true },
    })
    expect(w.get('select').attributes('disabled')).toBeDefined()
    expect(w.get('svg').attributes('aria-hidden')).toBe('true')
  })
})

describe('HkDataTable', () => {
  const columns = [
    { key: 'name', label: 'نام', rowHeader: true },
    { key: 'code', label: 'کد', wideOnly: true },
  ]
  const props = { columns, caption: 'فهرست', rowKey: (row: { id: number }) => row.id }
  it('shows cells from the row or from a slot, and asks for more with the same button', async () => {
    const w = mount(HkDataTable<{ id: number; name: string; code: string }>, {
      props: { ...props, rows: [{ id: 1, name: 'صندوق', code: '۱۱۰۱' }], hasMore: true },
      slots: { 'cell-code': '<b class="code">کد خودم</b>' },
    })
    expect(w.get('th[scope="row"]').text()).toBe('صندوق')
    expect(w.get('.code').text()).toBe('کد خودم')
    // ستون کم‌اهمیت در گوشی پنهان است
    expect(w.findAll('th[scope="col"]')[1]?.classes()).toContain('hidden')
    await w.get('button').trigger('click')
    expect(w.emitted('more')).toHaveLength(1)
    await w.setProps({ loadingMore: true })
    expect(w.get('button').attributes('aria-busy')).toBe('true')
    await w.setProps({ hasMore: false })
    expect(w.find('button').exists()).toBe(false)
  })
  it('says it is loading first, and only then that there is nothing', async () => {
    const w = mount(HkDataTable<{ id: number }>, {
      props: { ...props, rows: [], loading: true },
      slots: { empty: '<p class="empty">خالی</p>' },
    })
    expect(w.get('[role="status"]').text()).toContain('در حال')
    expect(w.find('.empty').exists()).toBe(false)
    await w.setProps({ loading: false })
    expect(w.find('.empty').exists()).toBe(true)
  })
  it('a wide table is a named region the keyboard can scroll', async () => {
    const w = mount(HkTable<{ id: number }>, { props: { ...props, rows: [{ id: 1 }] } })
    await nextTick()
    const region = w.get('[role="region"]')
    expect(region.attributes('tabindex')).toBe('0')
    expect(region.attributes('aria-label')).toBe('فهرست')
  })
})

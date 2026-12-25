import type { IsoDate } from '@hk/jalali'
import { toAmount, type Amount } from '@hk/money'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick, ref, type Component } from 'vue'
import {
  HkAmountInput,
  HkAppShell,
  HkBadge,
  HkButton,
  HkCard,
  HkEmptyState,
  HkFormField,
  HkInput,
  HkJalaliDateInput,
  HkLoadingState,
  HkModal,
  HkMoney,
  HkSegmented,
  HkSelect,
  HkSkeleton,
  HkStatCard,
  HkTable,
  HkToastHost,
  applyFxMode,
  applyTheme,
  clearToasts,
  detectFxMode,
  isTheme,
  preferredTheme,
  toast,
  toasts,
} from '../src/index.ts'
import { router } from './setup.ts'

afterEach(() => {
  clearToasts()
  document.body.innerHTML = ''
})

describe('HkButton', () => {
  it('a text button can say which row it belongs to', () => {
    const w = mount(HkButton, { props: { label: 'ویرایش «انبار»' }, slots: { default: 'ویرایش' } })
    expect(w.attributes('aria-label')).toBe('ویرایش «انبار»')
    expect(w.text()).toBe('ویرایش')
    expect(mount(HkButton, { slots: { default: 'ویرایش' } }).attributes('aria-label')).toBeUndefined()
  })

  it('icon-only buttons expose their i18n label as accessible name', () => {
    const w = mount(HkButton, { props: { iconOnly: true, label: 'بستن', variant: 'ghost' }, slots: { default: '×' } })
    expect(w.attributes('aria-label')).toBe('بستن')
    expect(w.classes()).toContain('btn-ghost')
    expect(w.attributes('type')).toBe('button')
  })
  it('loading sets aria-busy and aria-disabled; lg is the POS touch size', () => {
    const w = mount(HkButton, { props: { loading: true, size: 'lg', variant: 'danger' } })
    expect(w.attributes('aria-disabled')).toBe('true')
    expect(w.attributes('aria-busy')).toBe('true')
    expect(w.classes()).toEqual(expect.arrayContaining(['btn-danger', 'btn-lg']))
  })
  it('keeps the focus while it works, but does nothing', async () => {
    const onClick = vi.fn()
    const onSubmit = vi.fn((event: Event) => event.preventDefault())
    const state = ref({ loading: false, disabled: false })
    const Host = defineComponent({
      setup: () => () =>
        h('form', { onSubmit }, [h(HkButton, { type: 'submit', ...state.value, onClick }, () => 'ذخیره')]),
    })
    const w = mount(Host, { attachTo: document.body })
    const button = w.get('button')
    button.element.focus()
    button.element.click()
    expect([onClick.mock.calls.length, onSubmit.mock.calls.length]).toEqual([1, 1])
    state.value = { loading: true, disabled: false }
    await nextTick()
    button.element.click()
    expect(button.element.disabled).toBe(false)
    expect(document.activeElement).toBe(button.element)
    // ذخیره شد و چیزی برای ذخیره نماند
    state.value = { loading: false, disabled: true }
    await nextTick()
    button.element.click()
    expect(document.activeElement).toBe(button.element)
    expect(button.attributes('aria-disabled')).toBe('true')
    expect([onClick.mock.calls.length, onSubmit.mock.calls.length]).toEqual([1, 1])
    button.element.blur()
    await nextTick()
    expect(button.element.disabled).toBe(true)
    state.value = { loading: false, disabled: false }
    await nextTick()
    button.element.click()
    expect([onClick.mock.calls.length, onSubmit.mock.calls.length]).toEqual([2, 2])
    w.unmount()
  })
})

describe('HkFormField + HkInput/HkSelect', () => {
  it('wires label, hint, error, aria-invalid and aria-describedby', () => {
    const w = mount(HkFormField, {
      props: { label: 'نام کاربری', hint: 'راهنما', error: 'خطا', required: true },
      slots: { default: () => h(HkInput as Component, { modelValue: '' }) },
    })
    const input = w.get('input')
    const label = w.get('label')
    expect(label.attributes('for')).toBe(input.attributes('id'))
    expect(input.attributes('aria-invalid')).toBe('true')
    expect(input.attributes('aria-required')).toBe('true')
    const ids = (input.attributes('aria-describedby') ?? '').split(' ')
    expect(ids).toHaveLength(2)
    for (const id of ids) expect(w.find(`#${CSS.escape(id)}`).exists()).toBe(true)
    expect(input.classes()).toContain('field-invalid')
  })
  it('select renders options and updates v-model', async () => {
    const model = ref<'a' | 'b'>('a')
    const w = mount(HkSelect<'a' | 'b'>, {
      props: {
        modelValue: model.value,
        'onUpdate:modelValue': (v: 'a' | 'b') => (model.value = v),
        options: [
          { value: 'a', label: 'الف' },
          { value: 'b', label: 'ب' },
        ],
      },
    })
    await w.get('select').setValue('b')
    expect(model.value).toBe('b')
  })
})

describe('HkMoney', () => {
  it('renders Persian digits, separators and parentheses in an LTR island', () => {
    const w = mount(HkMoney, { props: { amount: toAmount('-1234567'), unitLabel: 'ریال' } })
    const bdi = w.get('bdi')
    expect(bdi.attributes('dir')).toBe('ltr')
    expect(bdi.classes()).toContain('num')
    expect(bdi.text()).toBe('(۱٬۲۳۴٬۵۶۷)')
    expect(w.text()).toContain('ریال')
  })
  it('shows toman exactly', () => {
    const w = mount(HkMoney, { props: { amount: toAmount('123456'), unit: 'IRT', negative: 'minus' } })
    expect(w.get('bdi').text()).toBe('۱۲٬۳۴۵٫۶')
  })
})

describe('HkAmountInput', () => {
  it('turns toman input in any digits into an exact rial Amount', async () => {
    const model = ref<Amount | null>(null)
    const error = ref<string | null>(null)
    const w = mount(HkAmountInput, {
      props: {
        unit: 'IRT',
        modelValue: model.value,
        'onUpdate:modelValue': (v: Amount | null) => (model.value = v),
        error: error.value,
        'onUpdate:error': (v: string | null) => (error.value = v),
      },
    })
    const input = w.get('input')
    await input.setValue('۱۲۳۴۵')
    expect((input.element as HTMLInputElement).value).toBe('۱۲٬۳۴۵')
    await input.trigger('blur')
    expect(model.value).toBe('123450')
    expect(error.value).toBeNull()
  })
  it('rejects extra precision instead of rounding', async () => {
    const model = ref<Amount | null>(toAmount('10'))
    const error = ref<string | null>(null)
    const w = mount(HkAmountInput, {
      props: {
        modelValue: model.value,
        'onUpdate:modelValue': (v: Amount | null) => (model.value = v),
        error: error.value,
        'onUpdate:error': (v: string | null) => (error.value = v),
      },
    })
    await w.get('input').setValue('12.5')
    await w.get('input').trigger('blur')
    expect(model.value).toBeNull()
    expect(error.value).toContain('گرد نمی‌شود')
    await w.get('input').setValue('abc')
    await w.get('input').trigger('blur')
    expect(error.value).toBe('مبلغ معتبر نیست.')
    await w.get('input').setValue('')
    await w.get('input').trigger('blur')
    expect(error.value).toBeNull()
  })
})

describe('HkJalaliDateInput', () => {
  it('parses free typing in Persian digits into an ISO date and shows the Jalali form', async () => {
    const model = ref<string | null>(null)
    const w = mount(HkJalaliDateInput, {
      props: { modelValue: null, 'onUpdate:modelValue': (v: string | null) => (model.value = v) },
    })
    await w.get('input').setValue('۱۴۰۵/۸/۲۶')
    await w.get('input').trigger('blur')
    expect(model.value).toBe('2026-11-17')
    expect((w.get('input').element as HTMLInputElement).value).toBe('۱۴۰۵/۰۸/۲۶')
  })
  it('flags an impossible date', async () => {
    const error = ref<string | null>(null)
    const w = mount(HkJalaliDateInput, {
      props: { modelValue: null, error: null, 'onUpdate:error': (v: string | null) => (error.value = v) },
    })
    await w.get('input').setValue('1404/12/30')
    await w.get('input').trigger('blur')
    expect(error.value).toContain('معتبر نیست')
  })
  it('opens a keyboard calendar, moves with arrows and picks with Enter', async () => {
    const model = ref<IsoDate | null>('2026-11-17' as IsoDate)
    const w = mount(HkJalaliDateInput, {
      attachTo: document.body,
      props: { modelValue: model.value, 'onUpdate:modelValue': (v: IsoDate | null) => (model.value = v) },
    })
    await w.get('button[aria-expanded]').trigger('click')
    await nextTick()
    const grid = w.get('table[role="grid"]')
    expect(w.text()).toContain('آبان ۱۴۰۵')
    await grid.trigger('keydown', { key: 'ArrowLeft' })
    await grid.trigger('keydown', { key: 'Enter' })
    expect(model.value).toBe('2026-11-18')
    expect(w.find('table[role="grid"]').exists()).toBe(false)
    w.unmount()
  })
  it('the calendar stands under its field, whatever date it opens at and wherever its window is', async () => {
    const box = (x: number, y: number, width: number, height: number) => new DOMRect(x, y, width, height)
    const origin = { x: 300, y: 80 } // مبدأ position: fixed درون پنجره‌ای که هنوز در حال باز شدن است
    const rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      if (this.getAttribute('role') !== 'dialog') return box(400, 100, 300, 44)
      return box(origin.x + parseFloat(this.style.left), origin.y + parseFloat(this.style.top), 288, 270)
    })
    const at = () => {
      const { x, y } = document.querySelector('[role="dialog"]')?.getBoundingClientRect() ?? {}
      return { x, y }
    }
    // ماهی جز ماه امروز: با باز شدن، هم ماه عوض می‌شود و هم جای تقویم حساب می‌شود
    const w = mount(HkJalaliDateInput, { attachTo: document.body, props: { modelValue: '2020-03-21' as IsoDate } })
    await w.get('button[aria-expanded]').trigger('click')
    await flushPromises()
    expect(at()).toEqual({ x: 412, y: 152 })
    await w.get('button[aria-label="ماه بعد"]').trigger('click')
    await flushPromises()
    expect(at()).toEqual({ x: 412, y: 152 })

    Object.assign(origin, { x: 0, y: 0 }) // پویانمایی تمام شد و مبدأ خود صفحه است
    document.dispatchEvent(new Event('animationend'))
    await flushPromises()
    expect(at()).toEqual({ x: 412, y: 152 })
    w.unmount()
    rect.mockRestore()
  })
})

describe('HkModal', () => {
  it('is a labelled modal dialog that traps focus, closes on Esc and restores focus', async () => {
    const open = ref(false)
    const Host = defineComponent({
      setup: () => () => [
        h('button', { id: 'opener', onClick: () => (open.value = true) }, 'باز'),
        h(
          HkModal,
          { open: open.value, 'onUpdate:open': (v: boolean) => (open.value = v), title: 'سند جدید' },
          { default: () => [h('input', { id: 'first' }), h('button', { id: 'last' }, 'ثبت')] },
        ),
      ],
    })
    const w = mount(Host, { attachTo: document.body })
    const opener = document.getElementById('opener') as HTMLButtonElement
    opener.focus()
    opener.click()
    await flushPromises()
    const dialog = document.querySelector('[role="dialog"]') as HTMLElement
    expect(dialog.getAttribute('aria-modal')).toBe('true')
    const labelId = dialog.getAttribute('aria-labelledby') ?? ''
    expect(document.getElementById(labelId)?.textContent).toBe('سند جدید')
    expect(dialog.contains(document.activeElement)).toBe(true)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(open.value).toBe(false)
    expect(document.querySelector('[role="dialog"]')).toBeNull()
    expect(document.activeElement).toBe(opener)
    w.unmount()
  })

  const dialogs = () => Array.from(document.querySelectorAll<HTMLElement>('[role="dialog"]'))
  const button = (text: string) => {
    const found = Array.from(document.querySelectorAll('button')).find((b) => b.textContent.trim() === text)
    if (found === undefined) throw new Error(`no button ${text}`)
    return found
  }
  const escape = async () => {
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
  }
  /** پنجره‌ای که خود صفحه با v-if می‌سازد و برمی‌دارد */
  const vIfHost = async () => {
    const open = ref(false)
    const Host = defineComponent({
      setup: () => () => [
        h('button', { id: 'opener', onClick: () => (open.value = true) }, 'باز'),
        open.value
          ? h(
              HkModal,
              { open: true, 'onUpdate:open': () => (open.value = false), title: 'شرکت تازه' },
              { default: () => h(HkFormField, { label: 'نام' }, () => h(HkInput as Component, { modelValue: '' })) },
            )
          : null,
      ],
    })
    const w = mount(Host, { attachTo: document.body })
    const opener = button('باز')
    opener.focus()
    opener.click()
    await flushPromises()
    return { w, open, opener, input: document.querySelector('input') as HTMLInputElement }
  }

  it('gives the focus back when the page removes the whole component, and has no page banner', async () => {
    const { w, open, opener } = await vIfHost()
    expect(document.activeElement).not.toBe(opener)
    expect(dialogs()[0]?.querySelector('header, footer')).toBeNull() // «header» درون body یعنی سربرگ صفحه
    await escape()
    expect(open.value).toBe(false)
    expect(document.activeElement).toBe(opener)
    expect(document.body.classList.contains('overflow-hidden')).toBe(false)
    w.unmount()
  })

  it('asks before what the user typed is thrown away, by Esc, by the cross and by a click outside', async () => {
    const { w, open, opener, input } = await vIfHost()
    input.value = 'آفتاب'
    input.dispatchEvent(new Event('input', { bubbles: true }))
    for (const leave of [
      escape,
      async () => {
        dialogs()[0]?.querySelector<HTMLElement>('button[aria-label="بستن پنجره"]')?.click()
        await flushPromises()
      },
      async () => {
        dialogs()[0]?.parentElement?.click()
        await flushPromises()
      },
    ]) {
      input.focus()
      await leave()
      expect(open.value).toBe(true)
      expect(dialogs().at(-1)?.textContent).toContain('آنچه نوشته‌اید پاک شود؟')
      button('ادامه می‌دهم').click()
      await flushPromises()
      expect(dialogs()).toHaveLength(1)
      expect(dialogs()[0]?.contains(document.activeElement)).toBe(true)
    }
    await escape()
    await escape() // Esc دوم یعنی «ادامه می‌دهم»، نه «پاک شود»
    expect(open.value).toBe(true)
    await escape()
    button('پاک شود').click()
    await flushPromises()
    expect(open.value).toBe(false)
    expect(dialogs()).toHaveLength(0)
    expect(document.activeElement).toBe(opener)
    w.unmount()
  })
})

describe('HkToastHost', () => {
  it('puts success in a polite region and errors in an assertive one, with an i18n dismiss button', async () => {
    const w = mount(HkToastHost)
    toast('ذخیره شد', 'success')
    toast('خطای اتصال', 'error')
    await nextTick()
    expect(w.get('[aria-live="polite"]').text()).toContain('ذخیره شد')
    expect(w.get('[aria-live="assertive"]').text()).toContain('خطای اتصال')
    expect(toasts.find((x) => x.kind === 'error')?.timeout).toBe(0)
    const dismiss = w.findAll('button[aria-label="بستن اعلان"]')
    expect(dismiss).toHaveLength(2)
    await dismiss[0]?.trigger('click')
    expect(toasts).toHaveLength(1)
  })
})

describe('HkSegmented', () => {
  it('is a radiogroup with roving tabindex and arrow keys', async () => {
    const model = ref<'IRR' | 'IRT'>('IRR')
    const w = mount(HkSegmented<'IRR' | 'IRT'>, {
      attachTo: document.body,
      props: {
        label: 'واحد',
        modelValue: model.value,
        'onUpdate:modelValue': (v: 'IRR' | 'IRT') => (model.value = v),
        options: [
          { value: 'IRR', label: 'ریال' },
          { value: 'IRT', label: 'تومان' },
        ],
      },
    })
    const radios = w.findAll('[role="radio"]')
    expect(w.get('[role="radiogroup"]').attributes('aria-label')).toBe('واحد')
    expect(radios.map((r) => r.attributes('tabindex'))).toEqual(['0', '-1'])
    await radios[0]?.trigger('keydown', { key: 'End' })
    expect(model.value).toBe('IRT')
    await radios[0]?.trigger('keydown', { key: 'ArrowDown' })
    expect(model.value).toBe('IRT')
    w.unmount()
  })
})

describe('HkTable', () => {
  it('renders caption, column headers with scope and numeric cells aligned to the end', () => {
    const w = mount(HkTable<{ id: number; name: string; amount: string }>, {
      props: {
        caption: 'سندها',
        rowKey: (r: { id: number }) => r.id,
        columns: [
          { key: 'name', label: 'شرح', rowHeader: true },
          { key: 'amount', label: 'مبلغ', numeric: true },
        ],
        rows: [{ id: 1, name: 'فروش', amount: '۱۰' }],
      },
    })
    expect(w.get('caption').text()).toBe('سندها')
    expect(w.findAll('th[scope="col"]')).toHaveLength(2)
    expect(w.get('th[scope="row"]').text()).toBe('فروش')
    expect(w.get('td').classes()).toEqual(expect.arrayContaining(['text-end', 'num']))
  })
  it('shows the empty slot when there are no rows', () => {
    const w = mount(HkTable<{ id: number }>, {
      props: { caption: 'x', rowKey: (r: { id: number }) => r.id, columns: [{ key: 'id', label: 'id' }], rows: [] },
      slots: { empty: '<p class="empty">خالی</p>' },
    })
    expect(w.find('.empty').exists()).toBe(true)
  })
})

describe('presentational components', () => {
  it('render their content', () => {
    expect(mount(HkBadge, { props: { tone: 'success' }, slots: { default: 'باز' } }).classes()).toContain(
      'text-success',
    )
    expect(
      mount(HkCard, { props: { title: 'عنوان', headingLevel: 3 } })
        .find('h3')
        .text(),
    ).toBe('عنوان')
    expect(mount(HkEmptyState, { props: { title: 'خالی', text: 'متن' } }).text()).toContain('متن')
    expect(mount(HkLoadingState, { props: { label: 'در حال بارگذاری' } }).attributes('role')).toBe('status')
    expect(mount(HkSkeleton).attributes('aria-hidden')).toBe('true')
    const stat = mount(HkStatCard, {
      props: { label: 'نقد', amount: toAmount('2500000'), change: '+12%', trend: 'up' },
    })
    expect(stat.text()).toContain('۲٬۵۰۰٬۰۰۰')
  })
})

describe('HkAppShell', () => {
  it('builds an accessible nav with aria-current and a skip link', async () => {
    await router.push('/ledger/journal')
    const w = mount(HkAppShell, {
      props: {
        title: 'دفتر روزنامه',
        sections: [
          {
            key: 'acc',
            label: 'حسابداری',
            items: [
              { to: '/', label: 'پیشخوان' },
              { to: '/ledger/journal', label: 'دفتر روزنامه' },
            ],
          },
        ],
      },
    })
    await flushPromises()
    expect(w.get('a[href="#hk-main"]').text()).toBe('پرش به محتوای اصلی')
    expect(w.get('nav').attributes('aria-label')).toBe('منوی اصلی')
    const current = w.get('a[aria-current="page"]')
    expect(current.text()).toBe('دفتر روزنامه')
    expect(w.get('main').attributes('id')).toBe('hk-main')
    await w.get('[data-testid="theme-toggle"]').trigger('click')
    expect(w.emitted('toggleTheme')).toHaveLength(1)
    await w.get('button[aria-expanded]').trigger('click')
    expect(w.get('aside').classes()).toContain('flex')
  })

  it('on a phone the menu is a modal window: named, trapped, closed by Esc and by every link', async () => {
    await router.push('/')
    const w = mount(HkAppShell, {
      attachTo: document.body,
      props: {
        title: 'پیشخوان',
        sections: [{ key: 'home', label: 'خانه', items: [{ to: '/', label: 'پیشخوان' }] }],
      },
    })
    const menu = w.get('aside')
    const opener = w.get('button[aria-expanded]')
    const content = w.get('main').element.parentElement as HTMLElement
    const open = async () => {
      ;(opener.element as HTMLElement).focus()
      await opener.trigger('click')
      await flushPromises()
    }
    expect(menu.attributes('role')).toBeUndefined()
    await open()
    expect(menu.attributes()).toMatchObject({ role: 'dialog', 'aria-modal': 'true', 'aria-label': 'منوی اصلی' })
    expect(document.activeElement).toBe(w.get('button[aria-label="بستن منو"]').element)
    expect(content.hasAttribute('inert')).toBe(true)
    expect(document.body.classList.contains('overflow-hidden')).toBe(true)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })) // فوکوس هر جا باشد
    await flushPromises()
    expect(menu.attributes('role')).toBeUndefined()
    expect(content.hasAttribute('inert')).toBe(false)
    expect(document.activeElement).toBe(opener.element)
    await open()
    await menu.get('a').trigger('click') // همین صفحه: نشانی عوض نمی‌شود
    await flushPromises()
    expect(menu.attributes('role')).toBeUndefined()
    expect(document.body.classList.contains('overflow-hidden')).toBe(false)
    w.unmount()
  })
})

describe('theme and fx', () => {
  it('applies data-theme and data-fx on <html>', () => {
    applyTheme('light')
    expect(document.documentElement.dataset.theme).toBe('light')
    applyFxMode('lite')
    expect(document.documentElement.dataset.fx).toBe('lite')
    expect(isTheme('hc')).toBe(true)
    expect(isTheme('blue')).toBe(false)
  })
  it('detects lite mode and preferred theme from media queries', () => {
    const mm = (q: string) => (query: string) => ({ matches: query === q }) as MediaQueryList
    expect(preferredTheme({ matchMedia: mm('(prefers-contrast: more)') })).toBe('hc')
    expect(preferredTheme({ matchMedia: mm('(prefers-color-scheme: light)') })).toBe('light')
    expect(preferredTheme({ matchMedia: mm('none') })).toBe('dark')
    expect(detectFxMode({ matchMedia: mm('(prefers-reduced-motion: reduce)'), navigator: {} })).toBe('lite')
    expect(detectFxMode({ matchMedia: mm('none'), navigator: { hardwareConcurrency: 8, userAgent: 'x' } })).toBe('full')
    expect(
      detectFxMode({ matchMedia: mm('none'), navigator: { hardwareConcurrency: 8, userAgent: 'HesabKetab/1' } }),
    ).toBe('lite')
  })
})

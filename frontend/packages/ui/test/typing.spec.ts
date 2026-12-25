import type { IsoDate } from '@hk/jalali'
import { toAmount, type Amount } from '@hk/money'
import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, ref, type Component } from 'vue'
import { HkAmountInput, HkFormField, HkJalaliDateInput } from '../src/index.ts'

afterEach(() => {
  document.body.innerHTML = ''
})

/** تایپ واقعی: هر کلید در جای مکان‌نما می‌نشیند و رویداد input خودش را دارد (setValue همهٔ متن را یک‌باره می‌گذارد) */
function keyboard(input: HTMLInputElement) {
  const put = (data: string | null, inputType: string, from: number, to: number): void => {
    input.value = input.value.slice(0, from) + (data ?? '') + input.value.slice(to)
    const at = from + (data ?? '').length
    input.setSelectionRange(at, at)
    input.dispatchEvent(new InputEvent('input', { data, inputType, bubbles: true }))
  }
  const range = (): [number, number] => [input.selectionStart ?? 0, input.selectionEnd ?? 0]
  return {
    type: (text: string) => {
      for (const key of text) put(key, 'insertText', ...range())
    },
    backspace: () => {
      const [from, to] = range()
      put(null, 'deleteContentBackward', from === to ? Math.max(0, from - 1) : from, to)
    },
    paste: (text: string) => put(text, 'insertFromPaste', ...range()),
    caret: (at: number) => input.setSelectionRange(at, at),
  }
}

function amountField(unit: 'IRR' | 'IRT' = 'IRR', digits: 'fa' | 'latin' = 'fa', initial: Amount | null = null) {
  const model = ref(initial)
  const error = ref<string | null>(null)
  const w = mount(
    defineComponent({
      setup: () => () =>
        h(HkAmountInput as Component, {
          unit,
          digits,
          minorUnit: 0,
          modelValue: model.value,
          'onUpdate:modelValue': (v: Amount | null) => (model.value = v),
          error: error.value,
          'onUpdate:error': (v: string | null) => (error.value = v),
        }),
    }),
    { attachTo: document.body },
  )
  const input = w.get('input').element
  return { model, error, input, keys: keyboard(input), leave: () => w.get('input').trigger('blur') }
}

describe('HkAmountInput while typing', () => {
  it.each([
    ['12345', '۱۲٬۳۴۵', '12345'],
    ['12500000', '۱۲٬۵۰۰٬۰۰۰', '12500000'],
    ['۱۲۵۰۰۰۰۰', '۱۲٬۵۰۰٬۰۰۰', '12500000'],
    ['١٢٥٠٠٠٠٠', '۱۲٬۵۰۰٬۰۰۰', '12500000'],
    ['1,234,500', '۱٬۲۳۴٬۵۰۰', '1234500'],
    ['1 234 500', '۱٬۲۳۴٬۵۰۰', '1234500'],
    ['-1234567', '−۱٬۲۳۴٬۵۶۷', '-1234567'],
    ['007500', '۷٬۵۰۰', '7500'],
  ])('%s key by key becomes %s', async (typed, shown, rial) => {
    const { model, error, input, keys, leave } = amountField()
    keys.type(typed)
    await leave()
    expect(input.value).toBe(shown)
    expect(model.value).toBe(rial)
    expect(error.value).toBeNull()
  })

  it('toman is ten times exactly, with a decimal as the user typed it', async () => {
    const { model, input, keys, leave } = amountField('IRT')
    keys.type('12500000')
    await leave()
    expect(model.value).toBe('125000000')
    keys.caret(0)
    input.value = ''
    keys.type('12345.5')
    expect(input.value).toBe('۱۲٬۳۴۵.5')
    await leave()
    expect(model.value).toBe('123455')
    expect(input.value).toBe('۱۲٬۳۴۵٫۵')
  })

  it('keeps the caret where the user edits', () => {
    const { input, keys } = amountField()
    keys.type('1234500')
    keys.caret(1) // «۱|٬۲۳۴٬۵۰۰»
    keys.type('9')
    expect(input.value).toBe('۱۹٬۲۳۴٬۵۰۰')
    expect(input.selectionStart).toBe(2)
    keys.type('8')
    expect(input.value).toBe('۱۹۸٬۲۳۴٬۵۰۰')
    expect(input.selectionStart).toBe(3)
    keys.backspace()
    keys.backspace()
    keys.backspace()
    expect(input.value).toBe('۲۳۴٬۵۰۰')
    expect(input.selectionStart).toBe(0)
  })

  it('backspace over a separator does not trap the caret', () => {
    const { input, keys } = amountField()
    keys.type('1234')
    keys.caret(2) // پس از جداکننده
    keys.backspace()
    expect(input.value).toBe('۱٬۲۳۴')
    expect(input.selectionStart).toBe(1)
    keys.backspace()
    expect(input.value).toBe('۲۳۴')
  })

  it.each(['1,5', '12،50', '0,125', '1234,5'])(
    'a separator typed in the wrong place is never dropped silently: %s',
    async (typed) => {
      const { model, error, input, keys, leave } = amountField('IRR', 'fa', toAmount('7'))
      input.value = ''
      keys.type(typed)
      await leave()
      expect(model.value).toBeNull()
      expect(error.value).toBe('مبلغ معتبر نیست.')
      expect(input.value).not.toBe('')
    },
  )

  it('a pasted amount is read as strictly as before', async () => {
    const { model, error, input, keys, leave } = amountField()
    keys.type('1234')
    input.setSelectionRange(0, input.value.length)
    keys.paste('12٬50')
    await leave()
    expect(input.value).toBe('12٬50')
    expect(model.value).toBeNull()
    expect(error.value).toBe('مبلغ معتبر نیست.')
    input.setSelectionRange(0, input.value.length)
    keys.paste('1.234.500')
    await leave()
    expect(error.value).toBe('مبلغ معتبر نیست.')
    input.setSelectionRange(0, input.value.length)
    keys.paste('۲٬۵۰۰٬۰۰۰')
    await leave()
    expect(model.value).toBe('2500000')
  })

  it('what the user typed stays next to the error, and goes when a new amount arrives', async () => {
    const { model, error, input, keys, leave } = amountField('IRR', 'latin', toAmount('10'))
    input.value = ''
    keys.type('12.5')
    await leave()
    await flushPromises()
    expect(model.value).toBeNull()
    expect(error.value).toContain('گرد نمی‌شود')
    expect(input.value).toBe('12.5')
    model.value = toAmount('4200')
    await flushPromises()
    expect(input.value).toBe('4,200')
  })
})

function dateField(attrs: object = {}) {
  const model = ref<IsoDate | null>(null)
  const error = ref<string | null>(null)
  const onSubmit = vi.fn((event: Event) => event.preventDefault())
  const w = mount(
    defineComponent({
      setup: () => () =>
        h('form', { onSubmit }, [
          h(HkFormField, { label: 'تاریخ', error: error.value }, () =>
            h(HkJalaliDateInput as Component, {
              ...attrs,
              modelValue: model.value,
              'onUpdate:modelValue': (v: IsoDate | null) => (model.value = v),
              error: error.value,
              'onUpdate:error': (v: string | null) => (error.value = v),
            }),
          ),
          h('button', { type: 'button', id: 'outside' }, 'بیرون'),
        ]),
    }),
    { attachTo: document.body },
  )
  return { w, model, error, onSubmit, input: w.get('input') }
}

describe('HkJalaliDateInput while typing', () => {
  it.each(['2027/03/21', '۲۰۲۷/۰۳/۲۱', '0140/01/01', '1206/01/01', '1500/01/01'])(
    'refuses a year that is not of our time: %s',
    async (typed) => {
      const { model, error, input } = dateField()
      await input.setValue(typed)
      await input.trigger('blur')
      expect(model.value).toBeNull()
      expect(error.value).toContain('سال را شمسی بنویسید')
    },
  )

  it('tells the Jalali date of a Gregorian one, and does not choose it by itself', async () => {
    const { model, error, input } = dateField()
    await input.setValue('2027-03-21')
    await input.trigger('blur')
    expect(error.value).toContain('۱۴۰۶/۰۱/۰۱')
    expect(model.value).toBeNull()
    await input.setValue('2027-02-30')
    await input.trigger('blur')
    expect(error.value).toBe('سال را شمسی بنویسید؛ مثل ۱۴۰۶.')
  })

  it.each(['14060101', '۱۴۰۶۰۱۰۱'])('eight digits are a whole date: %s', async (typed) => {
    const { model, input } = dateField()
    await input.setValue(typed)
    await input.trigger('blur')
    expect(model.value).toBe('2027-03-21')
    expect(input.element.value).toBe('۱۴۰۶/۰۱/۰۱')
  })

  it('Enter takes the date and lets the form go; a wrong date holds it back', async () => {
    const { model, error, input } = dateField()
    const enter = async (): Promise<KeyboardEvent> => {
      const event = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })
      input.element.dispatchEvent(event)
      await flushPromises()
      return event
    }
    await input.setValue('1406/13/01')
    expect((await enter()).defaultPrevented).toBe(true)
    expect(error.value).toContain('معتبر نیست')
    await input.setValue('1406/1/1')
    expect((await enter()).defaultPrevented).toBe(false)
    expect(model.value).toBe('2027-03-21')
  })

  it('the calendar closes when the pointer or the focus goes elsewhere, not when it moves inside', async () => {
    const { w, input } = dateField()
    const open = async (): Promise<void> => {
      await w.get('button[aria-expanded]').trigger('click')
      await flushPromises()
      expect(w.find('[role="grid"]').exists()).toBe(true)
    }
    await open()
    w.get('[role="dialog"] p').element.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    await flushPromises()
    expect(w.find('[role="grid"]').exists()).toBe(true)
    document.body.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    await flushPromises()
    expect(w.find('[role="grid"]').exists()).toBe(false)
    await open()
    ;(document.querySelector('#outside') as HTMLElement).focus()
    await flushPromises()
    expect(w.find('[role="grid"]').exists()).toBe(false)
    expect(document.activeElement?.id).toBe('outside')
    expect(input.attributes('aria-invalid')).toBeUndefined()
  })
})

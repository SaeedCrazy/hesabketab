<script setup lang="ts">
import {
  JALALI_MONTHS_FA,
  addDays,
  formatJalali,
  fromJalali,
  jalaliInputProblem,
  jalaliMonthLength,
  parseJalaliInput,
  toJalali,
  todayIso,
  weekdayIndex,
  type IsoDate,
} from '@hk/jalali'
import { toPersianDigits } from '@hk/text'
import { CalendarDays, ChevronLeft, ChevronRight } from '@lucide/vue'
import { computed, inject, nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { FORM_FIELD_KEY } from '../composables/form-field.ts'

defineOptions({ inheritAttrs: false })

/**
 * ورود تاریخ جلالی (۰۱ §۵-۲۳-۶): تایپ آزاد (`۱۴۰۵/۸/۲۶`، `1405-08-26`، هر سه نوع رقم) و تقویم ماهانه با صفحه‌کلید
 * (پیکان‌ها، PageUp/PageDown برای ماه، Enter، Esc). خروجی ISO میلادی؛ تاریخ نامعتبر رد می‌شود و `v-model:error`
 * پیام را به HkFormField می‌دهد. هفته از شنبه است. Enter در فیلد تاریخ را می‌گیرد و فرم را می‌فرستد.
 */
const model = defineModel<IsoDate | null>({ default: null })
const error = defineModel<string | null>('error', { default: null })

const { t } = useI18n()
const field = inject(FORM_FIELD_KEY, null)
const id = useId()
const text = ref('')
const open = ref(false)
const cursor = ref<IsoDate>(todayIso())
const root = ref<HTMLElement | null>(null)
const input = ref<HTMLInputElement | null>(null)
const calendar = ref<HTMLElement | null>(null)
const place = ref({ top: 0, left: 0 })
const grid = ref<HTMLElement | null>(null)
const toggle = ref<HTMLButtonElement | null>(null)
const invalid = computed(() => Boolean(error.value) || (field?.invalid.value ?? false))

watch(
  model,
  (value) => {
    if (value && parseJalaliInput(text.value) !== value) text.value = formatJalali(value)
    if (!value && parseJalaliInput(text.value) !== null) text.value = ''
  },
  { immediate: true },
)

/** نتیجه: آیا متن فیلد پذیرفته شد */
function commit(): boolean {
  if (text.value.trim() === '') {
    model.value = null
    error.value = null
    return true
  }
  const iso = parseJalaliInput(text.value)
  if (iso) {
    model.value = iso
    error.value = null
    text.value = formatJalali(iso)
    return true
  }
  model.value = null
  error.value = whyNot()
  return false
}

function whyNot(): string {
  const problem = jalaliInputProblem(text.value)
  if (problem.reason === 'date') return t('ui.date.invalid')
  if (problem.gregorian === null) return t('ui.date.year')
  return t('ui.date.gregorian', { date: formatJalali(problem.gregorian) })
}

function onEnter(event: KeyboardEvent): void {
  if (!commit()) event.preventDefault()
}

const month = computed(() => {
  const { jy, jm } = toJalali(cursor.value)
  const first = fromJalali({ jy, jm, jd: 1 })
  const lead = weekdayIndex(first)
  const days = Array.from({ length: jalaliMonthLength(jy, jm) }, (_, i) => addDays(first, i))
  const cells: (IsoDate | null)[] = [...Array.from({ length: lead }, () => null), ...days]
  const weeks: (IsoDate | null)[][] = []
  for (let i = 0; i < cells.length; i += 7) weeks.push(cells.slice(i, i + 7))
  return { label: `${JALALI_MONTHS_FA[jm - 1] ?? ''} ${toPersianDigits(String(jy))}`, weeks }
})

watch(month, put, { flush: 'post' }) // ماه شش‌هفته‌ای بلندتر است

const WEEKDAY_SHORT = ['ش', 'ی', 'د', 'س', 'چ', 'پ', 'ج'] as const

async function openCalendar(): Promise<void> {
  cursor.value = model.value ?? todayIso()
  open.value = true
  await nextTick()
  put()
  focusCursor()
}

/**
 * تقویم `position: fixed` است تا بدنهٔ پیمایش‌پذیر پنجره آن را نبُرد: زیر فیلد، و اگر آن‌جا جا نباشد بالای آن؛ همیشه درون صفحه.
 * مبدأ `fixed` شاید نیای transformدار باشد، پس از جای کنونی خودش حساب می‌شود.
 */
function put(): void {
  const field = root.value?.getBoundingClientRect()
  const own = calendar.value?.getBoundingClientRect()
  if (field === undefined || own === undefined) return
  const gap = 8
  const rtl = getComputedStyle(root.value ?? document.body).direction === 'rtl'
  const below = field.bottom + gap
  const fits = below + own.height + gap <= window.innerHeight || field.top < window.innerHeight - field.bottom
  const top = fits ? below : field.top - gap - own.height
  const left = rtl ? field.left : field.right - own.width
  const inside = (at: number, size: number, limit: number): number => Math.max(gap, Math.min(at, limit - size - gap))
  place.value = {
    top: inside(top, own.height, window.innerHeight) - (own.top - place.value.top),
    left: inside(left, own.width, window.innerWidth) - (own.left - place.value.left),
  }
}

function onPointerDown(event: Event): void {
  if (!(event.target instanceof Node && root.value?.contains(event.target))) close(false)
}
/** relatedTarget خالی یعنی کلیک روی جای بی‌فوکوسِ خود تقویم یا رفتن به پنجرهٔ دیگر؛ بیرون را pointerdown می‌بیند. */
function onFocusOut(event: FocusEvent): void {
  if (open.value && event.relatedTarget instanceof Node && !root.value?.contains(event.relatedTarget)) close(false)
}
function listen(on: boolean): void {
  const change = on ? 'addEventListener' : 'removeEventListener'
  document[change]('pointerdown', onPointerDown, true)
  document[change]('scroll', put, true)
  document[change]('animationend', put, true) // پنجره‌ای که هنوز در حال باز شدن بود حالا سر جایش است
  window[change]('resize', put)
}
watch(open, listen)
onBeforeUnmount(() => {
  listen(false)
})

function focusCursor(): void {
  grid.value?.querySelector<HTMLElement>(`[data-date="${cursor.value}"]`)?.focus()
}

function close(returnFocus = true): void {
  open.value = false
  if (returnFocus) void nextTick(() => toggle.value?.focus())
}

function pick(iso: IsoDate): void {
  model.value = iso
  text.value = formatJalali(iso)
  error.value = null
  input.value?.dispatchEvent(new Event('change', { bubbles: true })) // پنجرهٔ دربرگیرنده می‌فهمد فرم دست خورده است
  close()
}

function shiftMonth(delta: number): void {
  const { jy, jm, jd } = toJalali(cursor.value)
  const m0 = jm - 1 + delta
  const ny = jy + Math.floor(m0 / 12)
  const nm = (((m0 % 12) + 12) % 12) + 1
  cursor.value = fromJalali({ jy: ny, jm: nm, jd: Math.min(jd, jalaliMonthLength(ny, nm)) })
  void nextTick(focusCursor)
}

function onGridKey(event: KeyboardEvent): void {
  // در RTL پیکان چپ روز بعد است
  const steps: Record<string, number> = { ArrowLeft: 1, ArrowRight: -1, ArrowDown: 7, ArrowUp: -7 }
  if (event.key in steps) {
    event.preventDefault()
    cursor.value = addDays(cursor.value, steps[event.key] ?? 0)
    void nextTick(focusCursor)
  } else if (event.key === 'PageDown' || event.key === 'PageUp') {
    event.preventDefault()
    shiftMonth(event.key === 'PageDown' ? 1 : -1)
  } else if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault()
    pick(cursor.value)
  } else if (event.key === 'Escape') {
    event.preventDefault()
    close()
  }
}
</script>

<template>
  <div ref="root" @focusout="onFocusOut">
    <div class="flex gap-2">
      <input
        v-bind="$attrs"
        :id="field?.id"
        ref="input"
        v-model="text"
        type="text"
        inputmode="numeric"
        dir="ltr"
        autocomplete="off"
        class="field num text-end"
        :placeholder="t('ui.date.placeholder')"
        :class="invalid ? 'field-invalid' : ''"
        :aria-invalid="invalid || undefined"
        :aria-describedby="field?.describedBy.value"
        :aria-required="field?.required.value || undefined"
        @blur="commit"
        @keydown.enter="onEnter"
      />
      <button
        ref="toggle"
        type="button"
        class="btn-ghost aspect-square h-11 px-0"
        :aria-label="t('ui.date.openCalendar')"
        :aria-expanded="open"
        :aria-controls="`${id}-cal`"
        @click="open ? close() : openCalendar()"
      >
        <CalendarDays class="size-4" aria-hidden="true" />
      </button>
    </div>
    <div
      v-if="open"
      :id="`${id}-cal`"
      ref="calendar"
      role="dialog"
      :aria-label="t('ui.date.calendar')"
      class="card fixed z-40 w-72 bg-overlay p-3"
      :style="{ top: `${place.top}px`, left: `${place.left}px` }"
      @keydown.esc.prevent="close()"
    >
      <div class="mb-2 flex items-center justify-between">
        <button
          type="button"
          class="grid size-8 place-items-center rounded-lg hover:bg-hover"
          :aria-label="t('ui.date.prevMonth')"
          @click="shiftMonth(-1)"
        >
          <ChevronRight class="size-4" aria-hidden="true" />
        </button>
        <p class="text-sm font-medium text-strong" aria-live="polite">{{ month.label }}</p>
        <button
          type="button"
          class="grid size-8 place-items-center rounded-lg hover:bg-hover"
          :aria-label="t('ui.date.nextMonth')"
          @click="shiftMonth(1)"
        >
          <ChevronLeft class="size-4" aria-hidden="true" />
        </button>
      </div>
      <table ref="grid" role="grid" class="w-full text-center text-sm" :aria-label="month.label" @keydown="onGridKey">
        <thead>
          <tr>
            <th v-for="d in WEEKDAY_SHORT" :key="d" scope="col" class="py-1 text-xs font-medium text-muted">{{ d }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(week, w) in month.weeks" :key="w">
            <td v-for="(day, i) in week" :key="i" class="p-0.5">
              <button
                v-if="day"
                type="button"
                class="num grid size-8 place-items-center rounded-lg"
                :class="day === model ? 'bg-brand text-on-brand' : 'text-default hover:bg-hover'"
                :data-date="day"
                :tabindex="day === cursor ? 0 : -1"
                :aria-selected="day === model"
                :aria-current="day === todayIso() ? 'date' : undefined"
                @click="pick(day)"
              >
                {{ formatJalali(day, 'D') }}
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<script setup lang="ts">
import {
  JALALI_MONTHS_FA,
  addDays,
  formatJalali,
  fromJalali,
  jalaliMonthLength,
  parseJalaliInput,
  toJalali,
  todayIso,
  weekdayIndex,
  type IsoDate,
} from '@hk/jalali'
import { toPersianDigits } from '@hk/text'
import { CalendarDays, ChevronLeft, ChevronRight } from '@lucide/vue'
import { computed, inject, nextTick, ref, useId, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { FORM_FIELD_KEY } from '../composables/form-field.ts'

defineOptions({ inheritAttrs: false })

/**
 * ورود تاریخ جلالی (۰۱ §۵-۲۳-۶): تایپ آزاد (`۱۴۰۵/۸/۲۶`، `1405-08-26`، هر سه نوع رقم) و تقویم ماهانه با صفحه‌کلید
 * (پیکان‌ها، PageUp/PageDown برای ماه، Enter، Esc). خروجی ISO میلادی؛ تاریخ نامعتبر رد می‌شود و `v-model:error`
 * پیام را به HkFormField می‌دهد. هفته از شنبه است.
 */
const model = defineModel<IsoDate | null>({ default: null })
const error = defineModel<string | null>('error', { default: null })

const { t } = useI18n()
const field = inject(FORM_FIELD_KEY, null)
const id = useId()
const text = ref('')
const open = ref(false)
const cursor = ref<IsoDate>(todayIso())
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

function commit(): void {
  if (text.value.trim() === '') {
    model.value = null
    error.value = null
    return
  }
  const iso = parseJalaliInput(text.value)
  if (iso) {
    model.value = iso
    error.value = null
    text.value = formatJalali(iso)
  } else {
    model.value = null
    error.value = t('ui.date.invalid')
  }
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

const WEEKDAY_SHORT = ['ش', 'ی', 'د', 'س', 'چ', 'پ', 'ج'] as const

async function openCalendar(): Promise<void> {
  cursor.value = model.value ?? todayIso()
  open.value = true
  await nextTick()
  focusCursor()
}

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
  <div class="relative">
    <div class="flex gap-2">
      <input
        v-bind="$attrs"
        :id="field?.id"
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
        @keydown.enter.prevent="commit"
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
      role="dialog"
      :aria-label="t('ui.date.calendar')"
      class="card absolute end-0 z-40 mt-2 w-72 bg-overlay p-3"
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

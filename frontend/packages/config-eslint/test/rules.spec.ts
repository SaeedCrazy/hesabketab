/* eslint-disable hk/no-physical-direction -- نمونه‌های درست و نادرست خود قاعده */
import { RuleTester } from 'eslint'
import vueParser from 'vue-eslint-parser'
import { describe, it } from 'vitest'
import { physicalHit, utilityOf } from '../src/rules/class-tokens.ts'
import noBareOutlineNone from '../src/rules/no-bare-outline-none.ts'
import noPhysicalDirection from '../src/rules/no-physical-direction.ts'

RuleTester.describe = describe
RuleTester.it = it
RuleTester.itOnly = it.only

const vueTester = new RuleTester({ languageOptions: { parser: vueParser, ecmaVersion: 2022, sourceType: 'module' } })
const tpl = (body: string) => `<template>${body}</template>`

describe('class-tokens', () => {
  it('strips variants, important and negative', ({ expect }) => {
    expect(utilityOf('md:hover:-ml-2!')).toBe('ml-2')
    expect(utilityOf('[&>*]:pr-4')).toBe('pr-4')
    expect(physicalHit('rtl:text-right')?.suggestion).toBe('text-end')
    expect(physicalHit('border-lime-500')).toBeNull()
    expect(physicalHit('ms-2')).toBeNull()
    expect(physicalHit('left')?.hasSuffix).toBe(false)
  })
})

vueTester.run('hk/no-physical-direction', noPhysicalDirection, {
  valid: [
    { filename: 'a.vue', code: tpl('<div class="ms-2 pe-4 start-0 text-end border-s rounded-e-lg"></div>') },
    { filename: 'a.vue', code: tpl(`<div :class="['ps-3', ok ? 'me-1' : 'ms-1']"></div>`) },
    { filename: 'a.vue', code: `<script setup lang="ts">const side = 'left'</script>` },
    { filename: 'a.vue', code: tpl('<p>margin-left</p>') },
  ],
  invalid: [
    { filename: 'a.vue', code: tpl('<div class="ml-2 text-right"></div>'), errors: 2 },
    { filename: 'a.vue', code: tpl(`<div :class="{ 'pr-4': x, 'border-l': y }"></div>`), errors: 2 },
    { filename: 'a.vue', code: tpl('<div :class="`left-0 ${x}`"></div>'), errors: 1 },
    { filename: 'a.vue', code: tpl('<div class="md:hover:-mr-3"></div>'), errors: 1 },
    { filename: 'a.vue', code: `<script setup lang="ts">const cls = 'flex rounded-tl-xl'</script>`, errors: 1 },
  ],
})

vueTester.run('hk/no-bare-outline-none', noBareOutlineNone, {
  valid: [
    { filename: 'a.vue', code: tpl('<button class="outline-none focus-visible:ring-2"></button>') },
    { filename: 'a.vue', code: tpl('<button class="btn"></button>') },
  ],
  invalid: [{ filename: 'a.vue', code: tpl('<button class="outline-none"></button>'), errors: 1 }],
})

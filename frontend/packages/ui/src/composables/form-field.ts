import type { ComputedRef, InjectionKey } from 'vue'

/** پیوند HkFormField با کنترل درونش: id، aria-describedby (راهنما و خطا)، aria-invalid و aria-required */
export interface FormFieldContext {
  id: string
  describedBy: ComputedRef<string | undefined>
  invalid: ComputedRef<boolean>
  required: ComputedRef<boolean>
}

export const FORM_FIELD_KEY: InjectionKey<FormFieldContext> = Symbol('hk-form-field')

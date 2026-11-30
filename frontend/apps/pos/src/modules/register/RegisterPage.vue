<script setup lang="ts">
import { isNegative, type Amount } from '@hk/money'
import { toPersianDigits } from '@hk/text'
import {
  HkAmountInput,
  HkBadge,
  HkButton,
  HkEmptyState,
  HkFormField,
  HkModal,
  HkMoney,
  HkSegmented,
  toast,
} from '@hk/ui'
import { Minus, Plus, ShoppingBasket, Trash2, Wifi, WifiOff } from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useCartStore } from '../../stores/cart.ts'
import { PRODUCTS, type Category, type Product } from './catalog.ts'

/**
 * پوستهٔ صندوق تمام‌صفحه (فقط رابط؛ فاز ۰): کالاها، سبد، جمع و مالیات، پرداخت و باقی‌مانده. هدف لمسی ≥ ۴۴px
 * (btn-lg)، liteMode همیشه روشن، بی WebGL و بی صدا (۰۱ §۵-۲۳-۱۰ و §۵-۲۳-۱۱). صف فرمان، LocalStore و همگام‌سازی
 * در فاز ۴ می‌آیند.
 */
const { t } = useI18n()
const cart = useCartStore()

const online = ref(typeof navigator === 'undefined' ? true : navigator.onLine)
const updateOnline = () => {
  online.value = navigator.onLine
}
onMounted(() => {
  window.addEventListener('online', updateOnline)
  window.addEventListener('offline', updateOnline)
})
onBeforeUnmount(() => {
  window.removeEventListener('online', updateOnline)
  window.removeEventListener('offline', updateOnline)
})

type Filter = 'all' | Category
const filter = ref<Filter>('all')
const filters = computed(() =>
  (['all', 'coffee', 'cold', 'bakery'] as const).map((value) => ({
    value,
    label: t(`pos.register.categories.${value}`),
  })),
)
const visible = computed<readonly Product[]>(() =>
  filter.value === 'all' ? PRODUCTS : PRODUCTS.filter((p) => p.category === filter.value),
)

const paying = ref(false)
const received = ref<Amount | null>(null)
const receivedError = ref<string | null>(null)
const change = computed(() => (received.value ? cart.changeFor(received.value) : null))
const short = computed(() => change.value !== null && isNegative(change.value))

function openPayment(): void {
  received.value = cart.total
  receivedError.value = null
  paying.value = true
}
function confirmSale(): void {
  if (!received.value || short.value) {
    receivedError.value = t('pos.register.payment.short')
    return
  }
  paying.value = false
  cart.clear()
  toast(t('pos.register.payment.done'), 'success')
}
</script>

<template>
  <div class="grid h-screen grid-rows-[auto_1fr] bg-base text-default">
    <header class="flex items-center gap-3 border-b border-subtle bg-sunken px-4 py-3">
      <h1 class="text-lg font-extrabold text-strong">{{ t('pos.register.title') }}</h1>
      <HkBadge tone="brand">{{ t('pos.register.device') }}</HkBadge>
      <HkBadge tone="success">{{ t('pos.register.shift') }}</HkBadge>
      <span class="flex-1" />
      <HkBadge :tone="online ? 'success' : 'warning'" data-testid="network-status">
        <component :is="online ? Wifi : WifiOff" class="size-3.5" aria-hidden="true" />
        {{ online ? t('pos.register.online') : t('pos.register.offline') }}
      </HkBadge>
    </header>

    <div class="grid min-h-0 grid-cols-1 md:grid-cols-[1fr_24rem]">
      <section class="flex min-h-0 flex-col gap-4 overflow-y-auto p-4" :aria-label="t('pos.register.products')">
        <HkSegmented v-model="filter" class="self-start" :options="filters" :label="t('pos.register.products')" />
        <ul class="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4" data-testid="products">
          <li v-for="product in visible" :key="product.key">
            <button
              type="button"
              class="card flex h-28 w-full flex-col items-start justify-between p-4 text-start hover:bg-hover"
              :data-product="product.key"
              @click="cart.addProduct(product)"
            >
              <span class="text-base font-bold text-strong">{{ t(`pos.products.${product.key}`) }}</span>
              <HkMoney :amount="product.price" class="text-sm text-secondary" />
            </button>
          </li>
        </ul>
      </section>

      <aside class="flex min-h-0 flex-col border-s border-subtle bg-sunken" :aria-label="t('pos.register.cart')">
        <h2 class="px-4 pt-4 text-base font-bold text-strong">{{ t('pos.register.cart') }}</h2>
        <div class="min-h-0 flex-1 overflow-y-auto px-4">
          <HkEmptyState
            v-if="cart.lines.length === 0"
            :icon="ShoppingBasket"
            :title="t('pos.register.emptyCart')"
            :text="t('pos.register.emptyCartHint')"
          />
          <ul v-else class="flex flex-col gap-2 py-3" data-testid="cart-lines">
            <li v-for="line in cart.lines" :key="line.key" class="flex items-center gap-2 rounded-xl bg-raised p-2">
              <div class="min-w-0 flex-1">
                <p class="truncate text-sm font-medium text-strong">{{ t(`pos.products.${line.key}`) }}</p>
                <p class="text-xs text-muted">
                  {{ t('pos.register.lineTotal') }}: <HkMoney :amount="cart.lineTotal(line)" data-testid="line-total" />
                </p>
              </div>
              <HkButton
                variant="ghost"
                size="lg"
                icon-only
                :label="t('common.actions.decrease')"
                @click="cart.decrement(line.key)"
              >
                <Minus class="size-4" aria-hidden="true" />
              </HkButton>
              <span class="w-8 text-center text-base font-bold" :aria-label="t('pos.register.quantity')"
                ><bdi dir="ltr" class="num">{{ toPersianDigits(String(line.qty)) }}</bdi></span
              >
              <HkButton
                variant="ghost"
                size="lg"
                icon-only
                :label="t('common.actions.increase')"
                @click="cart.increment(line.key)"
              >
                <Plus class="size-4" aria-hidden="true" />
              </HkButton>
              <HkButton
                variant="ghost"
                size="lg"
                icon-only
                :label="t('common.actions.remove')"
                @click="cart.remove(line.key)"
              >
                <Trash2 class="size-4" aria-hidden="true" />
              </HkButton>
            </li>
          </ul>
        </div>
        <dl class="flex flex-col gap-2 border-t border-subtle px-4 py-3 text-sm">
          <div class="flex justify-between">
            <dt class="text-secondary">{{ t('pos.register.subtotal') }}</dt>
            <dd data-testid="subtotal"><HkMoney :amount="cart.subtotal" /></dd>
          </div>
          <div class="flex justify-between">
            <dt class="text-secondary">{{ t('pos.register.tax') }}</dt>
            <dd data-testid="vat"><HkMoney :amount="cart.vat" /></dd>
          </div>
          <div class="flex justify-between text-lg font-extrabold text-strong">
            <dt>{{ t('pos.register.total') }}</dt>
            <dd data-testid="total"><HkMoney :amount="cart.total" :unit-label="t('common.units.IRR')" /></dd>
          </div>
        </dl>
        <div class="grid grid-cols-[auto_1fr] gap-2 p-4">
          <HkButton variant="ghost" size="lg" :disabled="cart.lines.length === 0" @click="cart.clear()">{{
            t('pos.register.clear')
          }}</HkButton>
          <HkButton size="lg" :disabled="cart.lines.length === 0" data-testid="pay" @click="openPayment">{{
            t('pos.register.pay')
          }}</HkButton>
        </div>
      </aside>
    </div>

    <HkModal v-model:open="paying" :title="t('pos.register.payment.title')" size="sm">
      <div class="flex flex-col gap-4">
        <p class="flex justify-between text-base">
          <span class="text-secondary">{{ t('pos.register.total') }}</span>
          <HkMoney :amount="cart.total" :unit-label="t('common.units.IRR')" class="font-bold text-strong" />
        </p>
        <HkFormField :label="t('pos.register.payment.received')" :error="receivedError">
          <HkAmountInput
            v-model="received"
            v-model:error="receivedError"
            size="lg"
            :unit-label="t('common.units.IRR')"
          />
        </HkFormField>
        <p v-if="change && !short" class="flex justify-between text-base" data-testid="change">
          <span class="text-secondary">{{ t('pos.register.payment.change') }}</span>
          <HkMoney :amount="change" class="font-bold text-success" />
        </p>
        <p v-if="short" class="text-sm text-danger" role="alert">{{ t('pos.register.payment.short') }}</p>
      </div>
      <template #footer>
        <HkButton variant="ghost" size="lg" @click="paying = false">{{ t('common.actions.cancel') }}</HkButton>
        <HkButton size="lg" data-testid="confirm-sale" @click="confirmSale">{{
          t('pos.register.payment.confirm')
        }}</HkButton>
      </template>
    </HkModal>
  </div>
</template>

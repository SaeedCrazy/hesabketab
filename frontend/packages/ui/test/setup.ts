import { createHkI18n } from '@hk/i18n'
import { config } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'

export const i18n = createHkI18n()
export const router = createRouter({
  history: createMemoryHistory(),
  routes: [
    { path: '/', component: { template: '<p>home</p>' } },
    { path: '/ledger/journal', component: { template: '<p>journal</p>' } },
  ],
})
config.global.plugins = [i18n, router]

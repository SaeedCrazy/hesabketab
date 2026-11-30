import { applyDocumentLocale, createHkI18n } from '@hk/i18n'
import { applyFxMode, detectFxMode } from '@hk/ui'
import { createPinia } from 'pinia'
import { createApp } from 'vue'
import App from './App.vue'
import { createAppRouter } from './router/index.ts'
import './styles/main.css'

applyDocumentLocale('fa')
applyFxMode(detectFxMode())

const app = createApp(App)
app.use(createPinia())
app.use(createAppRouter())
app.use(createHkI18n({ warnMissing: import.meta.env.DEV }))
app.mount('#app')

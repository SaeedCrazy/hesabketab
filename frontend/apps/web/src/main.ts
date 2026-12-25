import { applyDocumentLocale, createHkI18n } from '@hk/i18n'
import { applyFxMode, detectFxMode } from '@hk/ui'
import { createApp } from 'vue'
import App from './App.vue'
import { followSession, installWebApp } from './app/web.ts'
import './styles/main.css'

applyDocumentLocale('fa')
applyFxMode(detectFxMode())

const i18n = createHkI18n({ warnMissing: import.meta.env.DEV })
const app = createApp(App, { i18n })
const { gate } = installWebApp(app, { i18n })
followSession(app, gate)
app.mount('#app')

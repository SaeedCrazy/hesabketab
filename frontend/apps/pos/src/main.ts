import { applyDocumentLocale, createHkI18n } from '@hk/i18n'
import { applyFxMode, applyTheme } from '@hk/ui'
import { createPinia } from 'pinia'
import { createApp } from 'vue'
import App from './App.vue'
import { createPosRouter } from './router/index.ts'
import './styles/main.css'

/** صندوق: liteMode همیشه روشن است (D-23 بند ۶، ۰۱ §۵-۲۳-۱۱)؛ تم پیش‌فرض تیره */
applyDocumentLocale('fa')
applyFxMode('lite')
applyTheme('dark')

const app = createApp(App)
app.use(createPinia())
app.use(createPosRouter())
app.use(createHkI18n({ warnMissing: import.meta.env.DEV }))
app.mount('#app')

// ESLint (typescript-eslint) فایل .vue را نمی‌خواند؛ vue-tsc نوع واقعی را از خود SFC می‌گیرد و این اعلان را نادیده می‌گیرد
declare module '*.vue' {
  import type { DefineComponent } from 'vue'
  const component: DefineComponent
  export default component
}

# `@hk/config-ts`

پیش‌تنظیم‌های TypeScript همهٔ بسته‌ها و برنامه‌ها. پایهٔ مشترک در `frontend/tsconfig.base.json` است و این‌جا سه
گونه دارد: `lib.json` (منطق بی DOM: money، text، jalali)، `vue.json` (کد مرورگر و SFC) و `node.json` (اسکریپت،
پیکربندی Vite و آزمون‌های Node). هر بسته `tsconfig.json` خودش را با `extends` از یکی از این‌ها می‌سازد.

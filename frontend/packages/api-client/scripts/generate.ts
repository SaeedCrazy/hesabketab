/** `pnpm --filter @hk/api-client generate`؛ با `--stdin` سند را از ورودی می‌خواند و نتیجه را چاپ می‌کند (hk codegen all). */
import { readFileSync } from 'node:fs'
import { writeFile } from 'node:fs/promises'
import { TARGET, currentSchema, renderSchema } from './schema.ts'

if (process.argv.includes('--stdin')) process.stdout.write(await renderSchema(readFileSync(0, 'utf8')))
else await writeFile(TARGET, await currentSchema())

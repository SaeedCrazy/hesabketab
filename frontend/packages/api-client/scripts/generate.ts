/** `pnpm --filter @hk/api-client generate`؛ با `--stdin` سند را از ورودی می‌خواند و نتیجه را چاپ می‌کند (hk codegen all). */
import { writeFile } from 'node:fs/promises'
import { text } from 'node:stream/consumers'
import { TARGET, currentSchema, renderSchema } from './schema.ts'

if (process.argv.includes('--stdin')) process.stdout.write(await renderSchema(await text(process.stdin)))
else await writeFile(TARGET, await currentSchema())

import { readFileSync } from 'node:fs'

/**
 * بردارهای طلایی مشترک SQL، پایتون و TypeScript از مسیر واقعی مخزن خوانده می‌شوند (نه کپی)، تا هر تغییر بردار
 * هر سه پیاده‌سازی را هم‌زمان بسنجد: docs/design/sql/tests/*.json
 */
export const GOLDEN_DIR = new URL('../../../../docs/design/sql/tests/', import.meta.url)

export function readGolden(name: string): unknown {
  return JSON.parse(readFileSync(new URL(name, GOLDEN_DIR), 'utf8'))
}

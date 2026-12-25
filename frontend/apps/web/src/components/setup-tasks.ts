import type { HkProblem } from '@hk/api-client'

export interface SetupTask {
  readonly code: string
  readonly title_key: string
  readonly link: string
}

const isTask = (value: unknown): value is SetupTask =>
  typeof value === 'object' && value !== null && 'title_key' in value && 'link' in value

/** کارهای راه‌اندازی که ۴۰۹ `core.setup.required` و `ledger.mapping.setup_required` با خود دارند */
export function tasksOf(problem: HkProblem): readonly SetupTask[] {
  if (!problem.is('core.setup.required', 'ledger.mapping.setup_required')) return []
  const found = problem.params['setup_tasks'] ?? problem.params['tasks']
  return Array.isArray(found) ? found.filter(isTask) : []
}

/** پیوند سرور فقط مسیری درون همین برنامه است؛ هر چیز دیگری پیوند نمی‌شود. */
export function localLink(link: string): string | null {
  return /^\/(?![/\\])/u.test(link) ? link : null
}

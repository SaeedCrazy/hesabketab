import type { components } from '@hk/api-client'

export type PostingKey = components['schemas']['PostingKeyOut']
export type PostingRule = components['schemas']['PostingRuleOut']

/** قاعدهٔ پیش‌فرض یک کلید: بی شرط و در همین روز معتبر. قاعده‌های شرط‌دار استثناهایی‌اند که همراه قالب آمده‌اند. */
export function defaultRule(rules: readonly PostingRule[], key: string, today: string): PostingRule | undefined {
  return rules
    .filter((rule) => rule.posting_key === key && rule.is_active && isPlain(rule))
    .filter((rule) => rule.valid_from <= today && today <= rule.valid_to)
    .sort((a, b) => a.priority - b.priority)[0]
}

export const isPlain = (rule: PostingRule): boolean => Object.keys(rule.conditions).length === 0

/** تغییری که از یک روز آینده آغاز می‌شود و هنوز نرسیده است */
export function comingRule(rules: readonly PostingRule[], key: string, today: string): PostingRule | undefined {
  return rules
    .filter((rule) => rule.posting_key === key && rule.is_active && isPlain(rule) && rule.valid_from > today)
    .sort((a, b) => a.valid_from.localeCompare(b.valid_from))[0]
}

/** گروه‌های صفحه به ترتیب نخستین دیدن ماژول در فهرست سرور */
export function byModule(keys: readonly PostingKey[]): readonly { module: string; keys: readonly PostingKey[] }[] {
  const groups = new Map<string, PostingKey[]>()
  for (const key of keys) groups.set(key.owner_module, [...(groups.get(key.owner_module) ?? []), key])
  return [...groups].map(([module, own]) => ({ module, keys: own }))
}

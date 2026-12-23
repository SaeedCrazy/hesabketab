/**
 * polyfillهای گزینشی core-js برای build ردهٔ B (Chromium ≥ ۸۸). فهرست صریح است، نه تشخیص خودکار (توصیهٔ plugin-legacy).
 *
 * این جدول فقط APIهایی را دارد که core-js برایشان polyfill دارد، نه همهٔ APIهای پس از ۸۸ را. بقیه را
 * `scripts/compat/scan.ts` از دادهٔ MDN می‌شناسد و چون polyfill ندارند، فقط با آزمون بودن قابلیت در کد یا با دلیل در
 * `ALLOWED` می‌پذیرد. یک API این جدول وقتی پذیرفته است که همهٔ polyfillهایش در `MODERN_POLYFILLS` باشند. کمینهٔ نسخه با
 * دادهٔ MDN آزموده می‌شود (`test/compat-scan.spec.ts`).
 */
export const API_POLYFILLS: Readonly<Record<string, { minChrome: number; polyfills: readonly string[] }>> = {
  /** Array.prototype.at و String.prototype.at (Chrome 92) */
  at: { minChrome: 92, polyfills: ['es.array.at', 'es.string.at-alternative', 'es.typed-array.at'] },
  /** Object.hasOwn (Chrome 93) */
  hasOwn: { minChrome: 93, polyfills: ['es.object.has-own'] },
  /** Array.prototype.findLast / findLastIndex (Chrome 97) */
  findLast: { minChrome: 97, polyfills: ['es.array.find-last', 'es.typed-array.find-last'] },
  findLastIndex: { minChrome: 97, polyfills: ['es.array.find-last-index', 'es.typed-array.find-last-index'] },
  /** structuredClone (Chrome 98) */
  structuredClone: { minChrome: 98, polyfills: ['web.structured-clone'] },
  /** Array.prototype.toSorted/toReversed/toSpliced (Chrome 110) */
  toSorted: { minChrome: 110, polyfills: ['es.array.to-sorted'] },
  toReversed: { minChrome: 110, polyfills: ['es.array.to-reversed'] },
  toSpliced: { minChrome: 110, polyfills: ['es.array.to-spliced'] },
  /** String.prototype.isWellFormed/toWellFormed (Chrome 111) */
  isWellFormed: { minChrome: 111, polyfills: ['es.string.is-well-formed'] },
  toWellFormed: { minChrome: 111, polyfills: ['es.string.to-well-formed'] },
  /** Object.groupBy / Map.groupBy (Chrome 117) */
  groupBy: { minChrome: 117, polyfills: ['es.object.group-by', 'es.map.group-by'] },
  /** Promise.withResolvers (Chrome 119) */
  withResolvers: { minChrome: 119, polyfills: ['es.promise.with-resolvers'] },
  /** Array.fromAsync (Chrome 121) */
  fromAsync: { minChrome: 121, polyfills: ['es.array.from-async'] },
  /** متدهای مجموعه (Chrome 122) */
  union: { minChrome: 122, polyfills: ['es.set.union.v2'] },
  intersection: { minChrome: 122, polyfills: ['es.set.intersection.v2'] },
  difference: { minChrome: 122, polyfills: ['es.set.difference.v2'] },
  symmetricDifference: { minChrome: 122, polyfills: ['es.set.symmetric-difference.v2'] },
  isSubsetOf: { minChrome: 122, polyfills: ['es.set.is-subset-of.v2'] },
  isSupersetOf: { minChrome: 122, polyfills: ['es.set.is-superset-of.v2'] },
  isDisjointFrom: { minChrome: 122, polyfills: ['es.set.is-disjoint-from.v2'] },
}

/**
 * polyfillهایی که واقعاً در bundle صندوق لازم‌اند (خروجی اسکنر روی کد فعلی؛ هر API تازه اسکنر را قرمز می‌کند تا این
 * فهرست آگاهانه به‌روز شود).
 */
export const MODERN_POLYFILLS: readonly string[] = [
  // Vue 3.5 reactivity آرایهٔ واکنشی را برای این متدها instrument می‌کند (`reactiveReadArray(this).toSorted()`)؛ کد ما
  // آن‌ها را صدا نمی‌زند، ولی polyfill ارزان (~۲ KB) خطای زمان اجرای احتمالی در ۸۸ را کامل می‌بندد
  'es.array.to-reversed',
  'es.array.to-sorted',
  'es.array.to-spliced',
]

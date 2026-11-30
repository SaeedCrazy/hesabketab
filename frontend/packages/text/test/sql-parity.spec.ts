import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'
import fc from 'fast-check'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import {
  IRAN_ID_VALIDATORS,
  faSearchKey,
  isValidTaxid,
  normHeader,
  normalizeFaIdent,
  normalizeFaText,
  type IranIdKind,
} from '../src/index.ts'

/**
 * برابری تصادفی (fuzz) با پیاده‌سازی SQL روی PostgreSQL واقعی — فراتر از بردارهای طلایی.
 * فقط وقتی `HK_TEST_PG_DSN` (مثل `postgresql://postgres@localhost:5433/postgres`) تنظیم باشد اجرا می‌شود؛
 * پایگاه موقت `<HK_TEST_DB_PREFIX یا p0f_>textparity_<pid>` ساخته و در پایان حذف می‌شود.
 * توابع از همان فایل‌های طراحی (`HK_DESIGN_SQL_DIR`، پیش‌فرض docs/design/sql) برداشته می‌شوند.
 */
const DSN = process.env.HK_TEST_PG_DSN
const SQL_DIR = process.env.HK_DESIGN_SQL_DIR
  ? pathToFileURL(`${process.env.HK_DESIGN_SQL_DIR}/`)
  : new URL('../../../../docs/design/sql/', import.meta.url)
const DB = `${process.env.HK_TEST_DB_PREFIX ?? 'p0f_'}textparity_${process.pid}`

const FUNCTIONS: Record<string, string[]> = {
  '10_core.sql': ['core.fa_normalize_text', 'core.fa_normalize_ident', 'core.fa_search_key'],
  '25_masterdata.sql': [
    'ref.is_valid_national_code',
    'ref.is_valid_legal_national_id',
    'ref.is_valid_economic_code',
    'ref.is_valid_postal_code',
    'ref.is_valid_sheba',
    'ref.is_valid_card_number',
    'ref.gtin_check_digit',
    'ref.is_valid_gtin',
  ],
  '50_compliance.sql': [
    'tax.verhoeff_check_digit',
    'tax.hex_to_bigint',
    'tax.zfill',
    'tax.taxid_control_string',
    'tax.taxid_build',
    'tax.taxid_valid',
  ],
  '60_migration.sql': [
    'migration.norm_header',
    'migration.verhoeff_digit',
    'migration.hex_to_bigint',
    'migration.taxid_is_valid',
  ],
}

/** متن کامل `CREATE OR REPLACE FUNCTION name(...) … $tag$ … $tag$;` از فایل طراحی */
function extractFunction(sql: string, name: string): string {
  const start = sql.indexOf(`CREATE OR REPLACE FUNCTION ${name}(`)
  if (start < 0) throw new Error(`function ${name} not found`)
  const tag = /\bAS\s+(\$[a-z]*\$)/u.exec(sql.slice(start))
  if (!tag?.[1]) throw new Error(`no dollar quote for ${name}`)
  const bodyStart = start + tag.index + tag[0].length
  const end = sql.indexOf(`${tag[1]};`, bodyStart)
  return sql.slice(start, end + tag[1].length + 1)
}

function psql(db: string, input: string): string {
  const url = new URL(DSN ?? '')
  url.pathname = `/${db}`
  return execFileSync('psql', [url.toString(), '-X', '-q', '-At', '-v', 'ON_ERROR_STOP=1'], {
    input,
    encoding: 'utf8',
    maxBuffer: 64 << 20,
    env: { ...process.env, PGOPTIONS: '-c client_min_messages=warning' },
  })
}

const DELIM = '$hkjson$'
function sqlJson(db: string, select: string, data: unknown): unknown {
  const payload = JSON.stringify(data)
  if (payload.includes(DELIM)) throw new Error('payload delimiter clash')
  const query =
    `SELECT coalesce(json_agg(${select} ORDER BY i), '[]') ` +
    `FROM json_array_elements_text(${DELIM}${payload}${DELIM}::json) WITH ORDINALITY AS t(x, i);`
  return JSON.parse(psql(db, query))
}

const ALPHABET = [
  ...Array.from('يىكہابپتثجچحخدذرزژسشصضطظعغفقکگلمنوهیآأإٱؤئۀةء'),
  ...Array.from('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩0123456789'),
  'ـ',
  '\u{064B}',
  '\u{064E}',
  '\u{0651}',
  '\u{0670}',
  '\u{06D6}',
  '\u{06ED}',
  '\u{06C1}',
  '\u{0671}',
  '\u{200B}',
  '\u{200C}',
  '\u{200D}',
  '\u{200E}',
  '\u{200F}',
  '\u{202A}',
  '\u{202E}',
  '\u{2066}',
  '\u{2069}',
  '\u{FEFF}',
  '\u{00AD}',
  '\u{061C}',
  ' ',
  '\t',
  '\n',
  '\r',
  '\v',
  '\f',
  '\u{00A0}',
  '\u{2002}',
  '\u{2009}',
  '\u{202F}',
  '\u{3000}',
  '\u{0085}',
  '\u{2028}',
  '\u{2029}',
  '\u{FEFB}',
  '\u{FB8E}',
  '\u{FDFC}',
  '\u{FF21}',
  '\u{FF41}',
  '\u{0130}',
  '\u{00DF}',
  '\u{FB01}',
  ...Array.from('AZazIR-_.:/\\()[]{}#*,،%٪؛'),
]
const fuzz = fc.array(fc.constantFrom(...ALPHABET), { maxLength: 24 }).map((a) => a.join(''))
const sample = <T>(arb: fc.Arbitrary<T>, n: number, seed: number): T[] => fc.sample(arb, { numRuns: n, seed })

describe.skipIf(!DSN)('SQL parity on a real PostgreSQL (fuzz)', () => {
  beforeAll(() => {
    psql('postgres', `DROP DATABASE IF EXISTS "${DB}";`)
    // دقیقاً دستور R-DB (change-requests.md)؛ معنای `\s` و `lower()` در SQL به LC_CTYPE بسته است
    psql('postgres', `CREATE DATABASE "${DB}" ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C.UTF-8';`)
    let ddl = 'CREATE SCHEMA core; CREATE SCHEMA ref; CREATE SCHEMA tax; CREATE SCHEMA migration;\n'
    for (const [file, names] of Object.entries(FUNCTIONS)) {
      const sql = readFileSync(new URL(file, SQL_DIR), 'utf8')
      for (const name of names) ddl += `${extractFunction(sql, name)}\n`
    }
    psql(DB, ddl)
  }, 60_000)
  afterAll(() => {
    psql('postgres', `DROP DATABASE IF EXISTS "${DB}";`)
  })

  it('fa-norm-v1: text / ident / search agree on 3000 random strings', () => {
    const inputs = sample(fuzz, 3000, 1405)
    const rows = sqlJson(
      DB,
      'json_build_array(core.fa_normalize_text(x), core.fa_normalize_ident(x), core.fa_search_key(x))',
      inputs,
    ) as [string, string, string][]
    const mismatches = inputs
      .map((s, i) => ({ s, sql: rows[i], ts: [normalizeFaText(s), normalizeFaIdent(s), faSearchKey(s)] }))
      .filter((r) => JSON.stringify(r.sql) !== JSON.stringify(r.ts))
    expect(mismatches.slice(0, 5)).toEqual([])
  })

  it('migration.norm_header agrees on 3000 random strings', () => {
    const inputs = sample(fuzz, 3000, 1406)
    const rows = sqlJson(DB, 'migration.norm_header(x)', inputs) as string[]
    const mismatches = inputs.map((s, i) => ({ s, sql: rows[i], ts: normHeader(s) })).filter((r) => r.sql !== r.ts)
    expect(mismatches.slice(0, 5)).toEqual([])
  })

  it('ref.is_valid_* agree on random digit strings', () => {
    const digits = fc.oneof(
      fc.stringMatching(/^[0-9]{7,16}$/u),
      fc.stringMatching(/^IR[0-9]{24}$/u),
      fc.constantFrom('0000000000', '1111111111111111', ''),
    )
    // کلید معتبر کم است؛ بردارهای معتبر طلایی هم وارد نمونه می‌شوند تا شاخهٔ «معتبر» هم سنجیده شود
    const inputs = [
      ...sample(digits, 3000, 1407),
      '0013542419',
      '14003778990',
      'IR820540102680020817909002',
      '6037701689095443',
      '4006381333931',
    ]
    const kinds = Object.keys(IRAN_ID_VALIDATORS) as IranIdKind[]
    const cols = kinds.map((k) => `ref.is_valid_${k}(x)`).join(', ')
    const rows = sqlJson(DB, `json_build_array(${cols})`, inputs) as boolean[][]
    const mismatches = inputs.flatMap((s, i) =>
      kinds.filter((k, j) => IRAN_ID_VALIDATORS[k](s) !== rows[i]?.[j]).map((k) => ({ s, k })),
    )
    expect(mismatches.slice(0, 5)).toEqual([])
    expect(rows.filter((r) => r.some(Boolean)).length).toBeGreaterThan(100)
  })

  it('taxid: tax.taxid_valid and migration.taxid_is_valid agree with isValidTaxid', () => {
    const hex = Array.from('0123456789ABCDEF')
    const taxidLike = fc
      .tuple(
        fc.stringMatching(/^[0-9A-Z]{6}$/u),
        fc.array(fc.constantFrom(...hex), { minLength: 15, maxLength: 15 }),
        fc.integer({ min: 0, max: 9 }),
      )
      .map(([m, h, c]) => `${m}${h.join('')}${String(c)}`)
    const inputs = sample(taxidLike, 4000, 1408)
    const rows = sqlJson(DB, 'json_build_array(tax.taxid_valid(x), migration.taxid_is_valid(x))', inputs) as [
      boolean,
      boolean,
    ][]
    const mismatches = inputs.filter((s, i) => {
      const [tax, migration] = rows[i] ?? [null, null]
      return tax !== isValidTaxid(s) || migration !== isValidTaxid(s)
    })
    expect(mismatches.slice(0, 5)).toEqual([])
    expect(rows.filter((r) => r[0]).length).toBeGreaterThan(200)
  })
})

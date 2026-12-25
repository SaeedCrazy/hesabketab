import { run } from './process.ts'

/** خوشهٔ آزمون (`PG*` محیط، وگرنه خوشهٔ محلی توسعه) */
export const POSTGRES = {
  PGHOST: process.env.PGHOST ?? 'localhost',
  PGPORT: process.env.PGPORT ?? '5433',
  PGUSER: process.env.PGUSER ?? 'postgres',
  PGPASSWORD: process.env.PGPASSWORD ?? 'postgres',
}

export function psql(sql: string, database: string): string {
  const env = { ...process.env, ...POSTGRES }
  return run('psql', ['-X', '-q', '-At', '-v', 'ON_ERROR_STOP=1', '-d', database], env, { input: sql }).trim()
}

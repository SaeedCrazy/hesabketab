import { spawn, spawnSync, type ChildProcess } from 'node:child_process'
import { openSync, readFileSync } from 'node:fs'
import { connect } from 'node:net'

/** اجرای فرمان‌ها و فرایندهای این مجموعه. هر فرایندی که این‌جا ساخته شود، همین‌جا هم بسته می‌شود. */

export function run(
  command: string,
  args: readonly string[],
  env: NodeJS.ProcessEnv,
  { input, cwd }: { input?: string; cwd?: string } = {},
): string {
  const done = spawnSync(command, args, { env, encoding: 'utf8', input, cwd, maxBuffer: 16 * 1024 * 1024 })
  if (done.error) throw new Error(`${command}: ${done.error.message}`)
  if (done.status !== 0) {
    throw new Error(`${command} ${args.join(' ')} exited with ${String(done.status)}\n${done.stdout}\n${done.stderr}`)
  }
  return done.stdout
}

export interface Service {
  name: string
  child: ChildProcess
  log: string
}

export function start(
  name: string,
  command: string,
  args: readonly string[],
  env: NodeJS.ProcessEnv,
  log: string,
  cwd?: string,
): Service {
  const out = openSync(log, 'a')
  return { name, child: spawn(command, args, { env, cwd, stdio: ['ignore', out, out] }), log }
}

/** پایان با SIGTERM؛ فرایندی که در مهلت خودش نرفت کشته می‌شود */
export async function stop(service: Service, graceMs = 8_000): Promise<void> {
  const { child } = service
  if (child.exitCode !== null || child.signalCode !== null) return
  const gone = new Promise<void>((resolve) => child.once('exit', () => resolve()))
  child.kill('SIGTERM')
  const timer = setTimeout(() => child.kill('SIGKILL'), graceMs)
  await gone
  clearTimeout(timer)
}

const tail = (file: string): string => readFileSync(file, 'utf8').slice(-4_000)

export async function listening(service: Service, port: number, timeoutMs = 60_000): Promise<void> {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (service.child.exitCode !== null) throw new Error(`${service.name} stopped\n${tail(service.log)}`)
    if (await accepts(port)) return
    await sleep(100)
  }
  throw new Error(`${service.name} does not listen on ${String(port)}\n${tail(service.log)}`)
}

export function accepts(port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const socket = connect({ host: '127.0.0.1', port })
    socket.once('connect', () => {
      socket.destroy()
      resolve(true)
    })
    socket.once('error', () => resolve(false))
  })
}

export const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms))

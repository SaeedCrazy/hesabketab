/**
 * کد QR (ISO/IEC 18004) برای نشانی `otpauth://`: حالت بایت، سطح خطای M، نسخه‌های ۱ تا ۱۳ (تا ۳۳۱ بایت). راز رمزساز به هیچ سرویس
 * بیرونی داده نمی‌شود و برای یک صفحه وابستگی تازه‌ای هم لازم نیست.
 */

/** هر نسخه: تعداد بایت تصحیح هر بلوک، سپس (تعداد بلوک، بایت داده) برای یک یا دو گروه */
const BLOCKS: readonly (readonly number[])[] = [
  [10, 1, 16],
  [16, 1, 28],
  [26, 1, 44],
  [18, 2, 32],
  [24, 2, 43],
  [16, 4, 27],
  [18, 4, 31],
  [22, 2, 38, 2, 39],
  [22, 3, 36, 2, 37],
  [26, 4, 43, 1, 44],
  [30, 1, 50, 4, 51],
  [22, 6, 36, 2, 37],
  [22, 8, 37, 1, 38],
]
/** مرکز نقش‌های تراز، جز ۶ که در همهٔ نسخه‌ها هست */
const ALIGN: readonly (readonly number[])[] = [
  [],
  [18],
  [22],
  [26],
  [30],
  [34],
  [22, 38],
  [24, 42],
  [26, 46],
  [28, 50],
  [30, 54],
  [32, 58],
  [34, 62],
]
const MASKS: readonly ((row: number, col: number) => boolean)[] = [
  (r, c) => (r + c) % 2 === 0,
  (r) => r % 2 === 0,
  (_r, c) => c % 3 === 0,
  (r, c) => (r + c) % 3 === 0,
  (r, c) => (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0,
  (r, c) => ((r * c) % 2) + ((r * c) % 3) === 0,
  (r, c) => (((r * c) % 2) + ((r * c) % 3)) % 2 === 0,
  (r, c) => (((r + c) % 2) + ((r * c) % 3)) % 2 === 0,
]

/** ماتریس خانه‌های تیره، بی حاشیه */
export function qrMatrix(text: string): boolean[][] {
  const bytes = new TextEncoder().encode(text)
  const version = 1 + BLOCKS.findIndex((_, i) => bytes.length <= dataSize(i + 1) - (i + 1 < 10 ? 2 : 3))
  if (version === 0) throw new RangeError('the text does not fit in a QR code')
  const codewords = interleave(pad(bytes, version), version)

  let best: { score: number; cells: boolean[][] } | undefined
  for (const mask of MASKS.keys()) {
    const cells = draw(codewords, version, mask)
    const score = penalty(cells)
    if (best === undefined || score < best.score) best = { score, cells }
  }
  return best?.cells ?? []
}

function groups(version: number): number[] {
  const [, n1 = 0, size1 = 0, n2 = 0, size2 = 0] = BLOCKS[version - 1] ?? []
  return [...Array<number>(n1).fill(size1), ...Array<number>(n2).fill(size2)]
}

function dataSize(version: number): number {
  return groups(version).reduce((sum, size) => sum + size, 0)
}

function pad(bytes: Uint8Array, version: number): number[] {
  const bits: number[] = []
  const push = (value: number, length: number): void => {
    for (let i = length - 1; i >= 0; i -= 1) bits.push((value >>> i) & 1)
  }
  push(0b0100, 4)
  push(bytes.length, version < 10 ? 8 : 16)
  for (const byte of bytes) push(byte, 8)
  const size = dataSize(version)
  push(0, Math.min(4, size * 8 - bits.length))
  push(0, (8 - (bits.length % 8)) % 8)
  const out: number[] = []
  for (let i = 0; i < bits.length; i += 8) out.push(Number.parseInt(bits.slice(i, i + 8).join(''), 2))
  for (let filler = 0xec; out.length < size; filler ^= 0xec ^ 0x11) out.push(filler)
  return out
}

function interleave(data: number[], version: number): number[] {
  const correction = BLOCKS[version - 1]?.[0] ?? 0
  let from = 0
  const blocks = groups(version).map((size) => data.slice(from, (from += size)))
  const checks = blocks.map((block) => remainder(block, correction))
  const weave = (rows: number[][]): number[] =>
    Array.from({ length: Math.max(...rows.map((row) => row.length)) }, (_, i) =>
      rows.flatMap((row) => row[i] ?? []),
    ).flat()
  return [...weave(blocks), ...weave(checks)]
}

/** باقی‌ماندهٔ Reed–Solomon در GF(256) با چندجمله‌ای 0x11d */
function remainder(block: readonly number[], degree: number): number[] {
  let generator = [1]
  for (let i = 0, root = 1; i < degree; i += 1, root = times(root, 2)) {
    generator = [...generator, 0].map((value, k) => value ^ times(generator[k - 1] ?? 0, root))
  }
  const rest = [...block, ...Array<number>(degree).fill(0)]
  for (let i = 0; i < block.length; i += 1) {
    const lead = rest[i] ?? 0
    generator.forEach((value, k) => (rest[i + k] = (rest[i + k] ?? 0) ^ times(value, lead)))
  }
  return rest.slice(block.length)
}

function times(a: number, b: number): number {
  let product = 0
  for (let x = a, y = b; y > 0; y >>= 1, x = (x << 1) ^ (x > 127 ? 0x11d : 0)) if ((y & 1) === 1) product ^= x
  return product
}

/** کد BCH: داده و سپس باقی‌ماندهٔ تقسیم */
function bch(value: number, generator: number, degree: number): number {
  let rest = value << degree
  for (let bit = 31 - Math.clz32(rest); bit >= degree; bit = 31 - Math.clz32(rest)) rest ^= generator << (bit - degree)
  return (value << degree) | rest
}

function draw(codewords: readonly number[], version: number, mask: number): boolean[][] {
  const size = 17 + 4 * version
  const cells: (boolean | undefined)[][] = Array.from({ length: size }, () => Array<undefined>(size).fill(undefined))
  const set = (row: number, col: number, dark: boolean): void => {
    const line = cells[row]
    if (line !== undefined && col >= 0 && col < size) line[col] = dark
  }
  const free = (row: number, col: number): boolean => cells[row]?.[col] === undefined

  const square = (row: number, col: number, radius: number, dark: (distance: number) => boolean): void => {
    for (let r = -radius; r <= radius; r += 1)
      for (let c = -radius; c <= radius; c += 1) set(row + r, col + c, dark(Math.max(Math.abs(r), Math.abs(c))))
  }
  for (const [row, col] of [
    [3, 3],
    [3, size - 4],
    [size - 4, 3],
  ] as const)
    square(row, col, 4, (distance) => distance !== 2 && distance !== 4)

  const centres = version === 1 ? [] : [6, ...(ALIGN[version - 1] ?? [])]
  for (const row of centres)
    for (const col of centres) if (free(row, col)) square(row, col, 2, (distance) => distance !== 1)
  for (let i = 8; i < size - 8; i += 1) {
    if (free(6, i)) set(6, i, i % 2 === 0)
    if (free(i, 6)) set(i, 6, i % 2 === 0)
  }

  const format = bch(mask, 0x537, 10) ^ 0x5412 // سطح M دو بیت صفر است
  for (let i = 0; i < 15; i += 1) {
    const dark = ((format >>> i) & 1) === 1
    set(i < 6 ? i : i < 8 ? i + 1 : size - 15 + i, 8, dark)
    set(8, i < 8 ? size - 1 - i : i === 8 ? 7 : 14 - i, dark)
  }
  set(size - 8, 8, true)
  if (version >= 7) {
    const info = bch(version, 0x1f25, 12)
    for (let i = 0; i < 18; i += 1) {
      const dark = ((info >>> i) & 1) === 1
      const [a, b] = [Math.floor(i / 3), size - 11 + (i % 3)]
      set(a, b, dark)
      set(b, a, dark)
    }
  }

  const masked = MASKS[mask] ?? (() => false)
  let bit = 0
  let up = true
  for (let right = size - 1; right > 0; right -= 2, up = !up) {
    if (right === 6) right = 5 // ستون زمان‌بندی
    for (let step = 0; step < size; step += 1) {
      const row = up ? size - 1 - step : step
      for (const col of [right, right - 1]) {
        if (!free(row, col)) continue
        const dark = (((codewords[bit >>> 3] ?? 0) >>> (7 - (bit & 7))) & 1) === 1
        set(row, col, dark !== masked(row, col))
        bit += 1
      }
    }
  }
  return cells.map((line) => line.map((cell) => cell === true))
}

/** چهار قاعدهٔ استاندارد برای انتخاب نقابی که خواندنش آسان‌تر است */
function penalty(cells: readonly (readonly boolean[])[]): number {
  const size = cells.length
  const columns = cells.map((_, i) => cells.map((row) => row[i] === true))
  let score = 0
  for (const line of [...cells, ...columns]) {
    const text = line.map((dark) => (dark ? '1' : '0')).join('')
    for (const run of text.match(/0{5,}|1{5,}/gu) ?? []) score += run.length - 2
    score += 40 * (text.match(/(?=10111010000|00001011101)/gu)?.length ?? 0)
  }
  let dark = 0
  cells.forEach((line, r) => {
    line.forEach((cell, c) => {
      if (cell) dark += 1
      const below = cells[r + 1]
      if (below !== undefined && c + 1 < size && cell === line[c + 1] && cell === below[c] && cell === below[c + 1])
        score += 3
    })
  })
  return score + 10 * Math.floor(Math.abs((dark * 20) / (size * size) - 10))
}

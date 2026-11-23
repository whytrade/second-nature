// The workspace's logo. Kept as the owner gave it (drawn once as a picture in a canvas, so an
// SVG is only ever an image here and nothing in it runs; empty margins trimmed; sent as one
// PNG). Shown as a glass mark by the same process as every other mark (glass/tile.ts
// `glassOf`, as the provider marks in settings/connectMarks.ts): its own silhouette, traced
// from its pixels, is the shape; the shared material does the rest; its main colour is the
// tint (the `hue` tone). The silhouette is the logo's: where it is opaque (or, on a plain
// background, where it differs from it), with its holes. A filled badge keeps the marks drawn
// on it as holes. Nothing is smoothed into another form: corners stay corners. A picture with
// no clear shape (a photo, a busy full-colour image) is refused, never guessed at.
import type { GlassIcon } from '../components/glass/types'
import { glassOf } from '../components/glass/tile'

type P = [number, number]
const MAX = 512 // the longest side kept (the server takes no more)
const N = 512 // the raster the outline is read from
const SPAN = 15.4 // the shape's longest side on the 24-unit grid, before glassOf's 1.32
const SCALE = 1.32 // as the provider marks: fills about 20 of the 24 units

export class NoShape extends Error {}

function load(src: string): Promise<HTMLImageElement> {
  return new Promise((ok, fail) => {
    const img = new Image()
    img.decoding = 'async'
    img.onload = () => ok(img)
    img.onerror = () => fail(new Error("Can't read that picture"))
    img.src = src
  })
}

// ── the owner's picture → the PNG that is kept ────────────────────────────────

/** The picked picture as a PNG data URL: its own pixels, the empty margins trimmed. Refused
 *  (NoShape) when no clear shape can be read from it. */
export async function prepareLogo(file: File): Promise<string> {
  if (file.size > 8_000_000) throw new Error('That picture is too big')
  const url = URL.createObjectURL(file)
  try {
    const img = await load(url)
    const w0 = img.naturalWidth || MAX, h0 = img.naturalHeight || MAX
    const s0 = Math.min(1, 1600 / Math.max(w0, h0))
    const w = Math.max(1, Math.round(w0 * s0)), h = Math.max(1, Math.round(h0 * s0))
    const src = document.createElement('canvas')
    src.width = w; src.height = h
    const sctx = src.getContext('2d', { willReadFrequently: true })!
    sctx.drawImage(img, 0, 0, w, h)
    let d: Uint8ClampedArray
    try { d = sctx.getImageData(0, 0, w, h).data } catch { throw new Error("Can't read that picture") }
    let x0 = w, y0 = h, x1 = -1, y1 = -1
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
      if (d[(y * w + x) * 4 + 3] > 0) { if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y }
    }
    if (x1 < 0) throw new NoShape('That picture is empty')
    const bw = x1 - x0 + 1, bh = y1 - y0 + 1
    const s = Math.min(1, MAX / Math.max(bw, bh))
    const out = document.createElement('canvas')
    out.width = Math.max(1, Math.round(bw * s)); out.height = Math.max(1, Math.round(bh * s))
    const octx = out.getContext('2d')!
    octx.imageSmoothingQuality = 'high'
    octx.drawImage(src, x0, y0, bw, bh, 0, 0, out.width, out.height)
    shapeFrom(out) // refuses here, before anything is kept
    const blob = await new Promise<Blob | null>((ok) => out.toBlob(ok, 'image/png'))
    if (!blob) throw new Error("Can't read that picture")
    return await new Promise<string>((ok, fail) => {
      const r = new FileReader()
      r.onload = () => ok(String(r.result))
      r.onerror = () => fail(new Error("Can't read that picture"))
      r.readAsDataURL(blob)
    })
  } finally {
    URL.revokeObjectURL(url)
  }
}

// ── the silhouette ────────────────────────────────────────────────────────────

const lum = (r: number, g: number, b: number) => (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
const dist = (d: Uint8ClampedArray, i: number, c: number[]) => Math.hypot(d[i] - c[0], d[i + 1] - c[1], d[i + 2] - c[2])
const clamp = (x: number, a: number, b: number) => Math.min(b, Math.max(a, x))

/** How much of each pixel is the logo (0–1), for a picture drawn at its own size. */
export function inkOf(d: Uint8ClampedArray, w: number, h: number): Float32Array {
  const edge: number[] = []
  for (let x = 0; x < w; x++) edge.push(x, (h - 1) * w + x)
  for (let y = 1; y < h - 1; y++) edge.push(y * w, y * w + w - 1)
  const clear = edge.filter((i) => d[i * 4 + 3] < 32).length
  const ink = new Float32Array(w * h)
  if (clear >= edge.length * 0.04) {
    for (let i = 0; i < w * h; i++) ink[i] = d[i * 4 + 3] / 255 // see-through round it: where it is opaque
  } else {
    // opaque to the edge: a plain background (one colour all round) or no clear shape at all
    const solid = edge.filter((i) => d[i * 4 + 3] >= 32)
    const bg = [0, 1, 2].map((c) => solid.reduce((s, i) => s + d[i * 4 + c], 0) / solid.length)
    if (solid.filter((i) => dist(d, i * 4, bg) < 40).length < solid.length * 0.85) throw new NoShape('No clear shape in this picture')
    for (let i = 0; i < w * h; i++) ink[i] = (d[i * 4 + 3] / 255) * clamp((dist(d, i * 4, bg) - 30) / 40, 0, 1)
  }
  // inside the shape, what is drawn on it in another colour is a hole: on a filled badge every
  // other colour; elsewhere only white (a logo's negative space on the white it was made for)
  const main = mainColour(d, ink)
  if (!main) throw new NoShape('That picture is empty')
  let n = 0, x0 = w, y0 = h, x1 = 0, y1 = 0
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) if (ink[y * w + x] > 0.5) {
    n++; if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y
  }
  const badge = n / ((x1 - x0 + 1) * (y1 - y0 + 1)) > 0.8
  const mainWhite = lum(main[0], main[1], main[2]) > 0.9
  for (let i = 0; i < w * h; i++) {
    if (ink[i] <= 0) continue
    const p = i * 4
    const off = clamp((dist(d, p, main) - 50) / 40, 0, 1)
    const white = lum(d[p], d[p + 1], d[p + 2]) > 0.9 && Math.max(d[p], d[p + 1], d[p + 2]) - Math.min(d[p], d[p + 1], d[p + 2]) < 24
    if (badge || (white && !mainWhite)) ink[i] *= 1 - off
  }
  return ink
}

/** The colour the logo is drawn in most (where it is ink). */
function mainColour(d: Uint8ClampedArray, ink: Float32Array): number[] | null {
  const bins = new Map<number, number[]>()
  for (let i = 0; i < ink.length; i++) {
    if (ink[i] < 0.5) continue
    const p = i * 4
    const key = ((d[p] >> 5) << 6) | ((d[p + 1] >> 5) << 3) | (d[p + 2] >> 5)
    const b = bins.get(key) ?? [0, 0, 0, 0]
    b[0]++; b[1] += d[p]; b[2] += d[p + 1]; b[3] += d[p + 2]
    bins.set(key, b)
  }
  const top = [...bins.values()].sort((x, y) => y[0] - x[0])[0]
  return top ? [top[1] / top[0], top[2] / top[0], top[3] / top[0]] : null
}

/** Closed outlines where the ink crosses one half (marching squares), in raster units. */
function outlines(a: Float32Array, n: number): P[][] {
  const T = 0.5
  const v = (x: number, y: number) => (x < 0 || y < 0 || x >= n || y >= n ? 0 : a[y * n + x])
  const pos = new Map<string, P>()
  const adj = new Map<string, string[]>()
  const point = (h: boolean, x: number, y: number): string => {
    const key = `${h ? 'h' : 'v'}${x},${y}`
    if (!pos.has(key)) {
      const a0 = v(x, y), a1 = h ? v(x + 1, y) : v(x, y + 1)
      const t = a1 === a0 ? 0.5 : clamp((T - a0) / (a1 - a0), 0, 1)
      pos.set(key, h ? [x + 0.5 + t, y + 0.5] : [x + 0.5, y + 0.5 + t]) // pixel centres
    }
    return key
  }
  const link = (p: string, q: string) => {
    adj.set(p, [...(adj.get(p) ?? []), q])
    adj.set(q, [...(adj.get(q) ?? []), p])
  }
  for (let y = -1; y < n; y++) {
    for (let x = -1; x < n; x++) {
      const tl = v(x, y), tr = v(x + 1, y), br = v(x + 1, y + 1), bl = v(x, y + 1)
      const i = (tl >= T ? 8 : 0) | (tr >= T ? 4 : 0) | (br >= T ? 2 : 0) | (bl >= T ? 1 : 0)
      if (i === 0 || i === 15) continue
      const top = () => point(true, x, y), bottom = () => point(true, x, y + 1)
      const left = () => point(false, x, y), right = () => point(false, x + 1, y)
      const mid = (tl + tr + br + bl) / 4 >= T
      switch (i) {
        case 1: case 14: link(left(), bottom()); break
        case 2: case 13: link(bottom(), right()); break
        case 3: case 12: link(left(), right()); break
        case 4: case 11: link(top(), right()); break
        case 6: case 9: link(top(), bottom()); break
        case 7: case 8: link(left(), top()); break
        case 5: if (mid) { link(left(), top()); link(bottom(), right()) } else { link(top(), right()); link(left(), bottom()) } break
        case 10: if (mid) { link(top(), right()); link(left(), bottom()) } else { link(left(), top()); link(bottom(), right()) } break
      }
    }
  }
  const seen = new Set<string>()
  const loops: P[][] = []
  for (const start of adj.keys()) {
    if (seen.has(start)) continue
    const loop: P[] = []
    let prev = '', cur = start
    while (!seen.has(cur)) {
      seen.add(cur)
      loop.push(pos.get(cur)!)
      const next = (adj.get(cur) ?? []).find((k) => k !== prev && !seen.has(k)) ?? ''
      prev = cur
      if (!next) break
      cur = next
    }
    if (loop.length >= 3) loops.push(loop)
  }
  return loops
}

const area = (pts: P[]) => pts.reduce((s, p, i) => { const q = pts[(i + 1) % pts.length]; return s + (p[0] * q[1] - q[0] * p[1]) }, 0) / 2

function inside(p: P, poly: P[]): boolean {
  let hit = false
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j]
    if ((yi > p[1]) !== (yj > p[1]) && p[0] < ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi) hit = !hit
  }
  return hit
}

/** Fewer points along the same outline (within `eps` of it; corners are kept). */
function thin(pts: P[], eps: number): P[] {
  const rdp = (a: P[]): P[] => {
    if (a.length < 3) return a
    const [x1, y1] = a[0], [x2, y2] = a[a.length - 1]
    const len = Math.hypot(x2 - x1, y2 - y1) || 1e-9
    let far = 0, at = 0
    for (let i = 1; i < a.length - 1; i++) {
      const dd = Math.abs((y2 - y1) * a[i][0] - (x2 - x1) * a[i][1] + x2 * y1 - y2 * x1) / len
      if (dd > far) { far = dd; at = i }
    }
    return far > eps ? [...rdp(a.slice(0, at + 1)).slice(0, -1), ...rdp(a.slice(at))] : [a[0], a[a.length - 1]]
  }
  if (pts.length < 8) return pts
  const half = Math.floor(pts.length / 2)
  return [...rdp(pts.slice(0, half + 1)).slice(0, -1), ...rdp([...pts.slice(half), pts[0]]).slice(0, -1)]
}

const f = (n: number) => String(Math.round(n * 1000) / 1000)

/** The traced shape: one path on the 24-unit grid (outer outlines clockwise, holes the other
 *  way), its box there, and its main colour. */
export type LogoShape = { path: string; box: [number, number, number, number]; rgb: number[] }

/** The silhouette of a picture (a canvas or an image at its own size). Throws NoShape. */
export function shapeFrom(pic: HTMLCanvasElement | HTMLImageElement): LogoShape {
  const w = (pic as HTMLImageElement).naturalWidth || pic.width, h = (pic as HTMLImageElement).naturalHeight || pic.height
  // read at the raster's size, the longest side spanning SPAN of the 24 units
  const k = (N * (SPAN / 24)) / Math.max(w, h)
  const iw = Math.max(1, Math.round(w * k)), ih = Math.max(1, Math.round(h * k))
  const c = document.createElement('canvas')
  c.width = iw; c.height = ih
  const ctx = c.getContext('2d', { willReadFrequently: true })!
  ctx.imageSmoothingQuality = 'high'
  ctx.drawImage(pic, 0, 0, iw, ih)
  const d = ctx.getImageData(0, 0, iw, ih).data
  const ink = inkOf(d, iw, ih)
  const rgb = mainColour(d, ink)!
  // onto the N×N raster, centred
  const ox = Math.floor((N - iw) / 2), oy = Math.floor((N - ih) / 2)
  const a = new Float32Array(N * N)
  for (let y = 0; y < ih; y++) for (let x = 0; x < iw; x++) a[(y + oy) * N + x + ox] = ink[y * iw + x]
  const loops = outlines(a, N).filter((l) => Math.abs(area(l)) > 12)
  const total = loops.reduce((s, l) => s + Math.abs(area(l)), 0)
  if (!loops.length || total < N * N * 0.004) throw new NoShape('No clear shape in this picture')
  if (loops.length > 80) throw new NoShape('No clear shape in this picture')
  const u = 24 / N
  let bx0 = 24, by0 = 24, bx1 = 0, by1 = 0
  const path = loops.map((loop) => {
    const depth = loops.reduce((dd, other) => dd + (other !== loop && inside(loop[0], other) ? 1 : 0), 0)
    let pts = thin(loop, 0.5)
    if ((area(pts) > 0) === (depth % 2 === 1)) pts = pts.reverse() // outer clockwise, holes not
    return pts.map(([x, y], i) => {
      const X = x * u, Y = y * u
      bx0 = Math.min(bx0, X); by0 = Math.min(by0, Y); bx1 = Math.max(bx1, X); by1 = Math.max(by1, Y)
      return `${i ? 'L' : 'M'}${f(X)} ${f(Y)}`
    }).join('') + 'Z'
  }).join('')
  return { path, box: [bx0, by0, bx1, by1], rgb }
}

// ── the mark ──────────────────────────────────────────────────────────────────

/** sRGB 0–255 → oklch (L 0–1, C, H degrees). */
function oklch(r: number, g: number, b: number): [number, number, number] {
  const lin = (c: number) => { c /= 255; return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4 }
  const R = lin(r), G = lin(g), B = lin(b)
  const l = Math.cbrt(0.4122214708 * R + 0.5363325363 * G + 0.0514459929 * B)
  const m = Math.cbrt(0.2119034982 * R + 0.6806995451 * G + 0.1073969566 * B)
  const s = Math.cbrt(0.0883024619 * R + 0.2817188376 * G + 0.6299787005 * B)
  const L = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s
  const A = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s
  const Bb = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s
  return [L, Math.hypot(A, Bb), ((Math.atan2(Bb, A) * 180) / Math.PI + 360) % 360]
}

/** A logo as a glass mark: `icon` for <Glass icon>, its tint (`hue`, or none: graphite),
 *  and the shape's box on the 24-unit grid after scaling (to fit wide shapes). */
export type LogoMark = { icon: GlassIcon; hue: number | null; box: [number, number, number, number] }

const made = new Map<string, Promise<LogoMark | null>>()

export function markOf(src: string): Promise<LogoMark | null> {
  if (!made.has(src)) {
    made.set(src, load(src).then((img) => {
      const s = shapeFrom(img)
      const [, C, H] = oklch(s.rgb[0], s.rgb[1], s.rgb[2])
      const g = (v: number) => 12 + (v - 12) * SCALE
      return { icon: glassOf(s.path, SCALE), hue: C < 0.04 ? null : Math.round(H), box: [g(s.box[0]), g(s.box[1]), g(s.box[2]), g(s.box[3])] as [number, number, number, number] }
    }).catch(() => null))
  }
  return made.get(src)!
}

// Path builders for our glass drawings (24px grid). Every outline is emitted
// clockwise so shapes in one layer union under the nonzero rule; pass `hole`
// to wind a shape the other way and cut it out of what it sits on.
const f = (n: number) => String(Math.round(n * 100) / 100)
type P = [number, number]

export function rr(x: number, y: number, w: number, h: number, r: number, hole = false): string {
  r = Math.min(r, w / 2, h / 2)
  if (!hole) {
    return `M${f(x + r)} ${f(y)}H${f(x + w - r)}A${f(r)} ${f(r)} 0 0 1 ${f(x + w)} ${f(y + r)}V${f(y + h - r)}A${f(r)} ${f(r)} 0 0 1 ${f(x + w - r)} ${f(y + h)}H${f(x + r)}A${f(r)} ${f(r)} 0 0 1 ${f(x)} ${f(y + h - r)}V${f(y + r)}A${f(r)} ${f(r)} 0 0 1 ${f(x + r)} ${f(y)}Z`
  }
  return `M${f(x + r)} ${f(y)}A${f(r)} ${f(r)} 0 0 0 ${f(x)} ${f(y + r)}V${f(y + h - r)}A${f(r)} ${f(r)} 0 0 0 ${f(x + r)} ${f(y + h)}H${f(x + w - r)}A${f(r)} ${f(r)} 0 0 0 ${f(x + w)} ${f(y + h - r)}V${f(y + r)}A${f(r)} ${f(r)} 0 0 0 ${f(x + w - r)} ${f(y)}Z`
}

export function circle(cx: number, cy: number, r: number, hole = false): string {
  const s = hole ? 0 : 1
  return `M${f(cx - r)} ${f(cy)}A${f(r)} ${f(r)} 0 1 ${s} ${f(cx + r)} ${f(cy)}A${f(r)} ${f(r)} 0 1 ${s} ${f(cx - r)} ${f(cy)}Z`
}

/** A straight stroke of width w with round ends, as a filled outline. */
export function capsule(x1: number, y1: number, x2: number, y2: number, w: number, hole = false): string {
  const r = w / 2
  const len = Math.hypot(x2 - x1, y2 - y1) || 0.001
  const dx = (x2 - x1) / len, dy = (y2 - y1) / len
  // normal chosen so a→b→c→e runs clockwise on screen (y down)
  let nx = -dy, ny = dx
  const cw = (dx * ny - dy * nx) < 0
  if (cw === hole) { nx = -nx; ny = -ny }
  const a: P = [x1 + nx * r, y1 + ny * r], b: P = [x2 + nx * r, y2 + ny * r]
  const c: P = [x2 - nx * r, y2 - ny * r], e: P = [x1 - nx * r, y1 - ny * r]
  const s = hole ? 0 : 1
  return `M${f(a[0])} ${f(a[1])}L${f(b[0])} ${f(b[1])}A${f(r)} ${f(r)} 0 0 ${s} ${f(c[0])} ${f(c[1])}L${f(e[0])} ${f(e[1])}A${f(r)} ${f(r)} 0 0 ${s} ${f(a[0])} ${f(a[1])}Z`
}

/** A polyline stroke with round joins and ends (a union of capsules). */
export const band = (pts: P[], w: number) => pts.slice(1).map((p, i) => capsule(pts[i][0], pts[i][1], p[0], p[1], w)).join('')

/** Points along a quadratic curve. */
export function curve(p0: P, c: P, p1: P, n = 10): P[] {
  return Array.from({ length: n + 1 }, (_, i) => {
    const t = i / n, u = 1 - t
    return [u * u * p0[0] + 2 * u * t * c[0] + t * t * p1[0], u * u * p0[1] + 2 * u * t * c[1] + t * t * p1[1]] as P
  })
}

/** Points along a circular arc (degrees, 0 = east, clockwise on screen). */
export function arcPts(cx: number, cy: number, r: number, a0: number, a1: number, n = 12): P[] {
  return Array.from({ length: n + 1 }, (_, i) => {
    const t = ((a0 + ((a1 - a0) * i) / n) * Math.PI) / 180
    return [cx + r * Math.cos(t), cy + r * Math.sin(t)] as P
  })
}

const area = (pts: P[]) => pts.reduce((s, p, i) => { const q = pts[(i + 1) % pts.length]; return s + (p[0] * q[1] - q[0] * p[1]) }, 0)

/** A polygon with every corner rounded by a quadratic curve of radius ~r. */
export function roundedPoly(input: P[], r: number, hole = false): string {
  let pts = input.slice()
  if ((area(pts) > 0) === hole) pts = pts.reverse()
  const n = pts.length
  const out: string[] = []
  for (let i = 0; i < n; i++) {
    const prev = pts[(i - 1 + n) % n], cur = pts[i], next = pts[(i + 1) % n]
    const d1 = Math.hypot(cur[0] - prev[0], cur[1] - prev[1]), d2 = Math.hypot(next[0] - cur[0], next[1] - cur[1])
    const k1 = Math.min(r, d1 / 2) / d1, k2 = Math.min(r, d2 / 2) / d2
    const a: P = [cur[0] + (prev[0] - cur[0]) * k1, cur[1] + (prev[1] - cur[1]) * k1]
    const b: P = [cur[0] + (next[0] - cur[0]) * k2, cur[1] + (next[1] - cur[1]) * k2]
    out.push(`${i ? 'L' : 'M'}${f(a[0])} ${f(a[1])}Q${f(cur[0])} ${f(cur[1])} ${f(b[0])} ${f(b[1])}`)
  }
  return out.join('') + 'Z'
}

/** A four-pointed star with softly concave sides. */
export function star4(cx: number, cy: number, R: number, k = 0.2): string {
  const c = R * k
  return `M${f(cx)} ${f(cy - R)}Q${f(cx + c)} ${f(cy - c)} ${f(cx + R)} ${f(cy)}Q${f(cx + c)} ${f(cy + c)} ${f(cx)} ${f(cy + R)}Q${f(cx - c)} ${f(cy + c)} ${f(cx - R)} ${f(cy)}Q${f(cx - c)} ${f(cy - c)} ${f(cx)} ${f(cy - R)}Z`
}

/** A scalloped disc (a badge edge). */
export function scallop(cx: number, cy: number, R: number, lobes: number, depth: number): string {
  const N = lobes * 8
  const pts: P[] = Array.from({ length: N }, (_, i) => {
    const t = (i / N) * Math.PI * 2
    const r = R - depth * (0.5 - 0.5 * Math.cos(lobes * t))
    return [cx + r * Math.cos(t), cy + r * Math.sin(t)]
  })
  return `M${pts.map((p) => `${f(p[0])} ${f(p[1])}`).join('L')}Z`
}

export function ellipse(cx: number, cy: number, rx: number, ry: number, hole = false): string {
  const s = hole ? 0 : 1
  return `M${f(cx - rx)} ${f(cy)}A${f(rx)} ${f(ry)} 0 1 ${s} ${f(cx + rx)} ${f(cy)}A${f(rx)} ${f(ry)} 0 1 ${s} ${f(cx - rx)} ${f(cy)}Z`
}

/** Vertices of a regular polygon (clockwise, first vertex at `rot` degrees from north). */
export function polyPts(cx: number, cy: number, R: number, n: number, rot = 0): P[] {
  return Array.from({ length: n }, (_, i) => {
    const t = ((rot + (i * 360) / n - 90) * Math.PI) / 180
    return [cx + R * Math.cos(t), cy + R * Math.sin(t)] as P
  })
}

/** Vertices of an n-pointed star, first point straight up. */
export function starPts(cx: number, cy: number, R: number, r: number, n: number): P[] {
  return Array.from({ length: n * 2 }, (_, i) => {
    const t = ((i * 180) / n - 90) * (Math.PI / 180)
    const rad = i % 2 ? r : R
    return [cx + rad * Math.cos(t), cy + rad * Math.sin(t)] as P
  })
}

/** n round-ended spokes from a centre (gear teeth). */
export function spokes(cx: number, cy: number, R: number, w: number, n: number): string {
  return Array.from({ length: n }, (_, i) => {
    const t = (i / n) * Math.PI * 2
    return capsule(cx, cy, cx + (R - w / 2) * Math.cos(t), cy + (R - w / 2) * Math.sin(t), w)
  }).join('')
}

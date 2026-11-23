// A mark drawn as glass on its own: no tile behind it. The mark's silhouette is the frosted
// pane; the same silhouette, set a little down and to the right, is the solid body behind,
// the way our own drawings put a solid part behind a glass one.
import type { GlassIcon } from './types'

/** `d` is a whole silhouette on a 24px grid. `scale` grows it about the centre. */
export const glassOf = (d: string, scale = 1, depth = 0.55): GlassIcon => ({
  body: place(d, scale, depth),
  pane: place(d, scale, 0),
})

// Scale a path about the centre and shift it. Absolute commands scale and move;
// relative ones only scale. Handles M L H V C S Q T A Z in either case.
const ARGS: Record<string, number> = { M: 2, L: 2, H: 1, V: 1, C: 6, S: 4, Q: 4, T: 2, A: 7, Z: 0 }
function place(d: string, s: number, shift: number): string {
  const o = 12 - 12 * s + shift
  const f = (n: number) => String(Math.round(n * 1000) / 1000)
  const parts = d.match(/[A-Za-z]|-?(?:\d+\.?\d*|\.\d+)(?:e-?\d+)?/g) ?? []
  let out = '', cmd = '', i = 0
  while (i < parts.length) {
    if (/[A-Za-z]/.test(parts[i])) { cmd = parts[i++]; out += cmd; if (cmd.toUpperCase() === 'Z') continue }
    const up = cmd.toUpperCase(), abs = cmd === up
    const n = ARGS[up] ?? 0
    if (!n) continue
    const v = parts.slice(i, i + n).map(Number)
    i += n
    const xy = v.map((x, k) => {
      if (up === 'A' && k < 2) return f(x * s)          // radii
      if (up === 'A' && k < 5) return String(x)          // rotation and flags
      return f(abs ? x * s + o : x * s)
    })
    out += (/[A-Za-z]$/.test(out) ? '' : ' ') + xy.join(' ')
  }
  return out
}

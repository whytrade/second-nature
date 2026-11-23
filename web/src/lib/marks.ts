// Who and which workspace, as a mark: one glass icon (a person, a building) in a colour.
// The colours are a small set of swatches, the same six hues the glyphs already use plus
// graphite, so a mark with no colour chosen (picked from the name) is always one of them.
// A chosen colour is stored on the server (users.color, tenants.color); the people list
// and /auth/me carry it. Avatars are drawn by name, so the colours seen so far are kept
// here by name (no timer: filled from what the screens already load).
import { useSyncExternalStore } from 'react'
import type { Colour } from '../api/types'
import { HUES, hueOf } from '../components/Glyph'

export type { Colour }
export type Swatch = { key: Colour; hue: number | null }

/** In order round the wheel; graphite last. Hues match Glyph's HUES. */
export const SWATCHES: Swatch[] = [
  { key: 'blue', hue: HUES[0] },
  { key: 'teal', hue: HUES[1] },
  { key: 'green', hue: HUES[2] },
  { key: 'amber', hue: HUES[3] },
  { key: 'coral', hue: HUES[4] },
  { key: 'violet', hue: HUES[5] },
  { key: 'graphite', hue: null },
]
const BY_HUE = new Map<number, Colour>(SWATCHES.flatMap((s) => (s.hue == null ? [] : [[s.hue, s.key] as [number, Colour]])))
const BY_KEY = new Map<Colour, Swatch>(SWATCHES.map((s) => [s.key, s]))

/** The colour shown: the one chosen, else the one the seed (a name, an id) gives. */
export function colourOf(seed: string, chosen?: Colour | null): Colour {
  if (chosen && BY_KEY.has(chosen)) return chosen
  return BY_HUE.get(hueOf(seed || 'you')) ?? 'blue'
}

/** How a Glass icon draws a colour. */
export function toneOf(c: Colour): { tone: 'hue' | 'graphite'; hue?: number } {
  const s = BY_KEY.get(c)
  return s && s.hue != null ? { tone: 'hue', hue: s.hue } : { tone: 'graphite' }
}

// ── colours seen so far, by a person's name (lower-cased) ──
const known = new Map<string, Colour>()
const subs = new Set<() => void>()
let version = 0
const keyOf = (name: string) => name.trim().toLowerCase()

/** Remember the colours these people chose (from /people or /auth/me). */
export function learnColours(people: { name: string; color?: Colour | null }[]) {
  let changed = false
  for (const p of people) {
    if (!p.name || !p.color) continue
    const k = keyOf(p.name)
    if (known.get(k) !== p.color) { known.set(k, p.color); changed = true }
  }
  if (changed) { version++; subs.forEach((s) => s()) }
}

const subscribe = (cb: () => void) => { subs.add(cb); return () => { subs.delete(cb) } }

/** The colour this person chose, if it is known here; null: none chosen (or not seen yet). */
export function useChosenColour(name: string): Colour | null {
  useSyncExternalStore(subscribe, () => version)
  return known.get(keyOf(name)) ?? null
}

// The one overlay: a small companion to what the person is doing (components/Hud.tsx draws
// it). This is what it can hold and the rule for which one it shows.
//
// What it holds, weighed by how often it matters:
//   doing     what the person is doing now through it: talking, a draft (a claim that draws
//             its own content into the object, components/Dictation.tsx)
//   fact      something that just happened, from a toast (lib/toast.tsx): what he just did,
//             with Undo; an error in plain words. It passes.
//   next      the step that follows what he just decided (the next one waiting in the same
//             project): one suggestion, one press. It passes.
//   top       the one thing that matters most right now: no model connected, else the first
//             thing waiting on him. One press opens it. Absent while the page has it open.
//   work      the work he just gave: taken (where it went), its honest state while it runs,
//             then landed (one press opens it). It passes once landed.
//   hand      what he has in hand (lib/hand.ts), shown at rest only as a small way to talk
//             about it
//   rare      a computer asking, an update (a decision claim or an offer): small, one press
//   progress  something being brought while its place is off screen; being offline
//
// One thing holds the object. While he is talking, anything rare waits as the smallest mark
// beside it (press it to bring it forward); a fact that passes meanwhile is one quiet line.
import { useLayoutEffect, useRef, useSyncExternalStore } from 'react'

export type HudAction = { label: string; run: () => void }
export type Fact = { id: number; text: string; err: boolean; action?: HudAction; ms: number }
export type Offer = { id: string; text: string; action: HudAction; at: number }
export type Progress = { id: string; text: string; p?: number | null; at: number; off?: boolean }
export type Compact = { kind: 'mic'; live: boolean } | { kind: 'ask'; marks: number[] }
export type Claim = { id: string; kind: 'doing' | 'decision'; at: number; compact: Compact }
/** The next step after a decision: the next one waiting in the same project. */
export type Next = { id: string; kind: string; title: string; open: () => void; until: number }
/** Work just given: where it went, how it is going, and when it lands. */
export type Work = { id: string; ref: string; title: string; project: { id: string; name: string } | null; status: string; phase: 'taken' | 'running' | 'landed' }
/** What is at hand, at rest: a small way to talk about it. */
export type Rest = { kind: string; id: string; name: string; mark: string | null }
/** The one thing that matters most right now; a press opens it. */
export type Top = { id: string; kind: string; title: string; open: () => void }
export type Held =
  | { type: 'top'; top: Top }
  | { type: 'claim'; id: string }
  | { type: 'offer'; offer: Offer }
  | { type: 'fact'; fact: Fact }
  | { type: 'next'; next: Next }
  | { type: 'work'; work: Work }
  | { type: 'rest'; rest: Rest }
  | { type: 'progress'; progress: Progress }
/** The smallest mark beside what holds it: something rare waiting (pressed to bring it forward),
 *  or the way back to talking, or progress. */
export type Aside =
  | { type: 'waiting'; first: Claim | Offer; count: number }
  | { type: 'doing'; claim: Claim }
  | { type: 'progress'; progress: Progress }

type State = {
  facts: Fact[]; offers: Offer[]; progress: Progress[]; claims: Claim[]; focus: string | null
  host: { id: string; el: HTMLElement } | null; next: Next | null; work: Work | null; rest: Rest | null
  top: Top | null; shown: string | null
}
let s: State = { facts: [], offers: [], progress: [], claims: [], focus: null, host: null, next: null, work: null, rest: null, top: null, shown: null }
const subs = new Set<() => void>()
const set = (p: Partial<State>) => { s = { ...s, ...p }; subs.forEach((f) => f()) }
const subscribe = (f: () => void) => { subs.add(f); return () => { subs.delete(f) } }
export const useHudState = () => useSyncExternalStore(subscribe, () => s)

/** What holds the object, the mark beside it, and the line a passing fact gets. */
export function arrange(st: State): { held: Held | null; aside: Aside | null; note: Fact | null } {
  const rare: (Claim | Offer)[] = [...st.claims.filter((c) => c.kind === 'decision'), ...st.offers].sort((a, b) => a.at - b.at)
  const doing = st.claims.find((c) => c.kind === 'doing') ?? null
  const fact = st.facts[st.facts.length - 1] ?? null
  const shown = st.progress.filter((p) => p.off !== false).sort((a, b) => a.at - b.at)[0] ?? null
  const asHeld = (x: Claim | Offer): Held => ('kind' in x ? { type: 'claim', id: x.id } : { type: 'offer', offer: x })
  const focused = st.focus ? rare.find((d) => d.id === st.focus) ?? null : null
  let held: Held | null = null
  if (focused) held = asHeld(focused)
  else if (doing) held = { type: 'claim', id: doing.id }
  else if (fact) held = { type: 'fact', fact }
  else if (rare.length) held = asHeld(rare[0])
  else if (st.next) held = { type: 'next', next: st.next }
  else if (st.top && st.top.id !== st.shown) held = { type: 'top', top: st.top }
  else if (st.work) held = { type: 'work', work: st.work }
  else if (st.rest) held = { type: 'rest', rest: st.rest }
  else if (shown) held = { type: 'progress', progress: shown }
  let aside: Aside | null = null
  if (focused && doing) aside = { type: 'doing', claim: doing }
  else if (held?.type === 'claim' && held.id === doing?.id && rare.length) aside = { type: 'waiting', first: rare[0], count: rare.length }
  else if (shown && (held?.type === 'rest' || held?.type === 'work')) aside = { type: 'progress', progress: shown }
  const note = fact && held?.type === 'claim' && held.id === doing?.id ? fact : null
  return { held, aside, note }
}

let factSeq = 0
const factTimers = new Map<number, number>()
let paused = false
const expire = (f: Fact, ms = f.ms) => {
  window.clearTimeout(factTimers.get(f.id))
  factTimers.set(f.id, window.setTimeout(() => { factTimers.delete(f.id); set({ facts: s.facts.filter((x) => x.id !== f.id) }) }, ms))
}
let nextTimer = 0
let opener: ((id: string) => void) | null = null

export const hud = {
  /** A plain fact; it passes. The newest replaces the one before (they pass anyway). */
  fact(text: string, o: { err?: boolean; action?: HudAction } = {}) {
    const f: Fact = { id: ++factSeq, text, err: !!o.err, action: o.action, ms: o.err || o.action ? 6000 : 3200 }
    factTimers.forEach((t) => window.clearTimeout(t)); factTimers.clear()
    set({ facts: [f] })
    if (!paused) expire(f)
  },
  /** While the pointer rests on the object, what passes waits for it. */
  pause(on: boolean) {
    paused = on
    if (on) { factTimers.forEach((t) => window.clearTimeout(t)); factTimers.clear() } else s.facts.forEach((f) => expire(f, 1800))
  },
  dropFact(id: number) { window.clearTimeout(factTimers.get(id)); set({ facts: s.facts.filter((f) => f.id !== id) }) },
  /** A decision the app asks for; it waits until answered or withdrawn. */
  offer(o: Omit<Offer, 'at'>) {
    const was = s.offers.find((x) => x.id === o.id)
    set({ offers: [...s.offers.filter((x) => x.id !== o.id), { ...o, at: was?.at ?? Date.now() }] })
  },
  withdraw(id: string) { set({ offers: s.offers.filter((x) => x.id !== id), focus: s.focus === id ? null : s.focus }) },
  progress(id: string, p: Omit<Progress, 'id' | 'at'> | null) {
    const was = s.progress.find((x) => x.id === id)
    if (!p) { if (was) set({ progress: s.progress.filter((x) => x.id !== id) }); return }
    if (was && was.text === p.text && was.p === p.p && was.off === p.off) return
    set({ progress: [...s.progress.filter((x) => x.id !== id), { ...p, id, at: was?.at ?? Date.now() }] })
  },
  /** The next step, offered once; it passes on its own. */
  next(n: Omit<Next, 'until'> | null, ms = 9000) {
    window.clearTimeout(nextTimer)
    if (!n) { if (s.next) set({ next: null }); return }
    set({ next: { ...n, until: Date.now() + ms } })
    nextTimer = window.setTimeout(() => set({ next: null }), ms)
  },
  /** The one thing that matters most right now (null: nothing does). */
  top(t: Top | null) {
    if (s.top?.id === t?.id && s.top?.title === t?.title) { if (t && s.top) s.top.open = t.open; return }
    set({ top: t })
  },
  /** What the page already has open, so the object does not repeat it. */
  shown(id: string | null) { if (s.shown !== id) set({ shown: id }) },
  work(w: Work | null) { if (JSON.stringify(w) !== JSON.stringify(s.work)) set({ work: w }) },
  rest(r: Rest | null) { if (JSON.stringify(r) !== JSON.stringify(s.rest)) set({ rest: r }) },
  /** Open a task where the person is (set by the companion, which sits inside the page). */
  openTask(id: string) { opener?.(id) },
  setOpener(fn: ((id: string) => void) | null) { opener = fn },
  /** Bring a waiting thing forward (null: back to what the person is doing). */
  focus(id: string | null) { set({ focus: id }) },
  /** The object's content host for the claim that holds it (set by Hud.tsx). */
  host(h: { id: string; el: HTMLElement } | null) { if (s.host?.el !== h?.el || s.host?.id !== h?.id) set({ host: h }) },
}

/** A source that draws its own content into the object. Returns the element to portal into
 *  while it holds the object; null while it waits (the object shows its compact form). */
export function useHudClaim(id: string, kind: Claim['kind'], active: boolean, compact: Compact): HTMLElement | null {
  const st = useHudState()
  const since = useRef(0)
  const key = JSON.stringify(compact)
  useLayoutEffect(() => {
    if (!active) {
      since.current = 0
      if (s.claims.some((c) => c.id === id)) set({ claims: s.claims.filter((c) => c.id !== id), focus: s.focus === id ? null : s.focus })
      return
    }
    if (!since.current) since.current = Date.now()
    const was = s.claims.find((c) => c.id === id)
    if (was && JSON.stringify(was.compact) === key && was.kind === kind) return
    set({ claims: [...s.claims.filter((c) => c.id !== id), { id, kind, at: since.current, compact: JSON.parse(key) as Compact }] })
  }, [id, kind, active, key])
  useLayoutEffect(() => () => { if (s.claims.some((c) => c.id === id)) set({ claims: s.claims.filter((c) => c.id !== id) }) }, [id])
  return active && st.host?.id === id ? st.host.el : null
}

// The quiet fallback for a device that arrives with no link: it asks, and a signed-in screen
// nearby lets it in with one press. Both sides show the same mark (two bars in two of the
// product's six hues, from one number), so the person can tell which device is asking.
//   DeviceMark — the pairing mark
//   DeviceAsk  — the asking device (signed out): a row that says where it stands
//   DeviceAsks — on every signed-in screen (mounted in Shell), drawn inside the one overlay
//                (components/Hud.tsx) as a small decision; a link of the person's that was
//                used is said there too, as a plain fact with Remove (lib/joined.ts)
import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'
import { api, ApiError, type Me } from '../api/client'
import type { AnsweredAsk, DeviceAsk as Ask, AskState, DeviceKind } from '../api/types'
import { HUES } from './Glyph'
import { useHudClaim } from '../lib/hud'
import { sayJoined } from '../lib/joined'
import { useToast } from '../lib/toast'
import { Row, Section } from '../kit'

const HUE_NAMES: Record<number, string> = { 255: 'blue', 195: 'teal', 150: 'green', 80: 'amber', 20: 'red', 300: 'violet' }
const FAST = 600 // poll while something is live and the screen is visible
const LANDING = 200 // from a press until the device is in
const SLOW = 3000
const HOLD_MS = 8000 // a device let in stays this long (Undo), then goes

/** The pairing mark: two bars from one number. 0–215 = top hue · 36 + bottom hue · 6 +
 *  shape; shape = echo side (right, left) × lengths. */
export function DeviceMark({ mark, size = 24 }: { mark: number; size?: number }) {
  const top = HUES[Math.floor(mark / 36) % 6], bottom = HUES[Math.floor(mark / 6) % 6], shape = mark % 6
  const right = shape % 2 === 0, len = Math.floor(shape / 2)
  const wt = len === 1 ? 9 : 13.5, wb = len === 2 ? 9 : 13.5
  const bar = (x: number, y: number, w: number, hue: number) => (
    <rect x={x} y={y} width={w} height={6} rx={3} fill={`oklch(0.65 0.17 ${hue})`} />
  )
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" role="img" aria-label={`${HUE_NAMES[top]} and ${HUE_NAMES[bottom]}`}>
      {bar(right ? 3 : 21 - wt, 4.5, wt, top)}
      {bar(right ? 21 - wb : 3, 13.5, wb, bottom)}
    </svg>
  )
}

/** What this device is, from its own screen and pointer (no browser or maker names). */
function myKind(): DeviceKind {
  if (!window.matchMedia?.('(pointer: coarse)').matches) return 'computer'
  const short = Math.min(window.screen.width, window.screen.height, window.innerWidth || Infinity)
  return short < 600 ? 'phone' : 'tablet'
}

/** One ask at a time from this screen: a second start while one is on its way (a remount)
 *  shares it instead of making a new ask that would end the first. */
let asking: Promise<AskState> | null = null
const askOnce = (kind: DeviceKind) => (asking ??= api.ask(kind).finally(() => { asking = null }))

type Stage = 'starting' | 'asking' | 'seen' | 'accepted' | 'turned' | 'expired'
const LINE: Record<Stage, string> = {
  starting: 'Asking', asking: 'Accept it where you’re signed in', seen: 'Accept it where you’re signed in',
  accepted: 'Letting you in', turned: 'Turned away', expired: 'No answer',
}

/** The asking device: its mark and where it stands. `onIn` gets the signed-in person. */
export function DeviceAsk({ onIn }: { onIn: (me: Me) => void | Promise<void> }) {
  const [stage, setStage] = useState<Stage>('starting')
  const [mark, setMark] = useState<number | null>(null)
  // the server will not take an ask from here at all (it says why): nothing to ask again
  const [refused, setRefused] = useState<string | null>(null)
  const taking = useRef(false)

  const start = useCallback(async () => {
    setStage('starting')
    try {
      const r = await askOnce(myKind())
      if (r.state === 'asking') { setMark(r.mark); setStage(r.seen ? 'seen' : 'asking') } else setStage('turned')
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setRefused(e.message)
      setStage('expired')
    }
  }, [])
  useEffect(() => { void start() }, [start])

  const land = useCallback(async () => {
    if (taking.current) return
    taking.current = true
    setStage('accepted')
    try { await onIn(await api.askIn()) } catch { taking.current = false; setStage('expired') }
  }, [onIn])

  // While asking (and only while this screen is visible): where does it stand?
  const live = stage === 'asking' || stage === 'seen'
  useEffect(() => {
    if (!live) return
    let on = true, t = 0
    const look = async () => {
      if (!on) return
      if (!document.hidden) {
        try {
          const s: AskState = await api.askState()
          if (!on) return
          if (s.state === 'accepted') { void land(); return }
          if (s.state === 'turned_away') { setStage('turned'); return }
          if (s.state !== 'asking') { setStage('expired'); return }
          // the server's word on which ask is this browser's (so which mark), and whether it is seen
          setMark(s.mark)
          if (s.seen) setStage((x) => (x === 'asking' ? 'seen' : x))
        } catch { /* the next look */ }
      }
      t = window.setTimeout(look, FAST)
    }
    t = window.setTimeout(look, FAST)
    const onVis = () => { if (!document.hidden) { window.clearTimeout(t); void look() } }
    document.addEventListener('visibilitychange', onVis)
    return () => { on = false; window.clearTimeout(t); document.removeEventListener('visibilitychange', onVis) }
  }, [live, land])

  const ended = stage === 'turned' || stage === 'expired'
  return (
    <Section title="Asking to come in">
      <Row mark={mark === null ? null : <DeviceMark mark={mark} size={20} />} state={stage === 'accepted' ? 'running' : 'idle'}
        title={refused ?? LINE[stage]} testid="device-ask" attrs={{ 'data-state': stage }} focused={ended && !refused}
        verb={ended && !refused ? { label: 'Ask again', run: () => void start(), testid: 'ask-again' } : undefined} />
    </Section>
  )
}

// ── the signed-in side ─────────────────────────────────────────────────────────────

type Item = { ask: Ask; stage: 'seen' | 'pressed' | 'landed' }

/** On every signed-in screen: a device asking to come in, inside the one overlay. */
export function DeviceAsks() {
  const toast = useToast()
  const toastRef = useRef(toast)
  useEffect(() => { toastRef.current = toast })
  const [items, setItems] = useState<Item[]>([])
  const ref = useRef(items)
  useEffect(() => { ref.current = items }, [items])
  const holds = useRef(new Map<string, number>())

  const drop = useCallback((id: string) => setItems((prev) => prev.filter((it) => it.ask.id !== id)), [])
  const update = (id: string, stage: Item['stage']) => setItems((prev) => prev.map((it) => (it.ask.id === id ? { ...it, stage } : it)))

  const reconcile = useCallback((r: { asks: Ask[]; answered: AnsweredAsk[] }) => {
    setItems((prev) => {
      const waiting = new Set(r.asks.map((a) => a.id))
      const answered = new Map(r.answered.map((a) => [a.id, a]))
      const next = prev.flatMap((it): Item[] => {
        const a = answered.get(it.ask.id)
        if (a?.stage === 'in') return [{ ...it, stage: 'landed' }]
        if (it.stage === 'seen' && !waiting.has(it.ask.id)) return []
        if (it.stage === 'pressed' && !a) return []
        return [it]
      })
      for (const a of r.asks) if (!next.some((it) => it.ask.id === a.id)) next.push({ ask: a, stage: 'seen' })
      return next
    })
  }, [])

  // Poll: fast only while something is live, never while the screen is hidden.
  useEffect(() => {
    let on = true, t = 0
    const look = async () => {
      if (!on) return
      if (!document.hidden) {
        try {
          const r = await api.asks()
          // a link of theirs was used: a plain fact with Remove, wherever they are
          if (on) { reconcile(r); sayJoined(r.joined, toastRef.current) }
        } catch { /* quiet: next look */ }
      }
      const now = ref.current
      t = window.setTimeout(look, now.some((it) => it.stage === 'pressed') ? LANDING : now.length ? FAST : SLOW)
    }
    void look()
    const onVis = () => { if (!document.hidden) { window.clearTimeout(t); void look() } }
    document.addEventListener('visibilitychange', onVis)
    return () => { on = false; window.clearTimeout(t); document.removeEventListener('visibilitychange', onVis) }
  }, [reconcile])

  // Let in: it stays a while (Undo), then goes.
  useEffect(() => {
    for (const it of items) {
      const id = it.ask.id
      if (it.stage === 'landed' && !holds.current.has(id)) holds.current.set(id, window.setTimeout(() => drop(id), HOLD_MS))
    }
  }, [items, drop])
  useEffect(() => () => { for (const t of holds.current.values()) window.clearTimeout(t) }, [])

  const accept = async (id: string) => {
    update(id, 'pressed')
    try { await api.acceptAsk(id) } catch { drop(id) }
  }
  const turnAway = (id: string) => { drop(id); void api.turnAwayAsk(id).catch(() => undefined) }
  const undo = (id: string) => { drop(id); void api.undoAsk(id).catch(() => undefined) }

  const waiting = items.filter((it) => it.stage === 'seen')
  const host = useHudClaim('asks', 'decision', items.length > 0, { kind: 'ask', marks: (waiting.length ? waiting : items).map((it) => it.ask.mark) })
  if (!items.length || !host) return null
  // the one in front: one being let in, else the first asking
  const it = items.find((x) => x.stage !== 'seen') ?? items[0]
  const more = waiting.filter((x) => x.ask.id !== it.ask.id).length
  // what it is: a computer asking for the app says which computer
  const what = it.ask.label ?? it.ask.kind
  const say = it.stage === 'landed' ? <><b>The {what}</b> {it.ask.app ? 'has the app' : 'is signed in'}</>
    : <><b>A {what}</b> {it.ask.app ? 'is asking for the app' : 'is asking to sign in'}</>
  return createPortal(
    <div className="hud-row ask" role="status" data-testid="ask-cards" data-stage={it.stage}>
      <span className="hud-lead"><DeviceMark mark={it.ask.mark} size={20} /></span>
      <span className="hud-label">{say}{more > 0 && <span className="hud-meta">+{more}</span>}</span>
      <span className="hud-ctl">
        {it.stage === 'landed' && (
          <button type="button" className="btn btn-ghost hud-act" onClick={() => undo(it.ask.id)} data-testid="ask-undo">Undo</button>
        )}
        {it.stage === 'seen' && (
          <>
            <button type="button" className="btn btn-primary" data-testid="ask-accept" onClick={() => void accept(it.ask.id)}>Accept</button>
            <button type="button" className="icon-btn" onClick={() => turnAway(it.ask.id)} aria-label="Not now" title="Not now" data-testid="ask-turn-away"><X /></button>
          </>
        )}
      </span>
    </div>,
    host,
  )
}

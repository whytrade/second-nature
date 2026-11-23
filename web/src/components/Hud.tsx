// The one overlay: a small companion, low and centred over the page, absent when it has
// nothing to say. What it holds and why is lib/hud.ts; this draws it. It never stacks: it
// changes shape (its size eases from what it held to what it holds) and its content changes
// in place. Every state is one row on one rhythm: a mark, a label that truncates, and at most
// the one or two controls that save the person something (the app's own buttons and marks).
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ArrowDownToLine, X } from 'lucide-react'
import { arrange, hud, useHudState, type Aside, type Fact, type Held, type Next, type Offer, type Progress, type Rest, type Top, type Work } from '../lib/hud'
import { useSharedVoice } from '../lib/voice'
import { KindMark, ProjectMark, StatusRing, PROPOSAL_KIND } from './bits'
import { DeviceMark } from './DeviceAsk'
import { Glass } from './glass/Glass'

const still = () => typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
const EASE = 'cubic-bezier(0.32, 0.72, 0, 1)'
const MORPH_MS = 420
const OUT_MS = 260

export function Hud() {
  const st = useHudState()
  const { held, aside, note } = arrange(st)
  const present = !!held || !!aside

  // Offline is a quiet state of its own (the browser says so).
  useEffect(() => {
    const look = () => hud.progress('offline', navigator.onLine === false ? { text: 'Offline' } : null)
    look()
    window.addEventListener('online', look)
    window.addEventListener('offline', look)
    return () => { window.removeEventListener('online', look); window.removeEventListener('offline', look) }
  }, [])

  usePageProgress()

  // Absent when there is nothing to say; it goes with what it last held, not as an empty shape.
  const last = useRef({ held, aside, note })
  if (present) last.current = { held, aside, note }
  const [gone, setGone] = useState(!present)
  const [leaving, setLeaving] = useState(false)
  useEffect(() => {
    if (present) { setGone(false); setLeaving(false); return }
    if (gone) return
    if (still()) { setGone(true); return }
    setLeaving(true)
    const t = window.setTimeout(() => { setGone(true); setLeaving(false) }, OUT_MS)
    return () => window.clearTimeout(t)
  }, [present, gone])

  // One shape: its size eases from what it held to what it holds, from wherever it is mid-way.
  const shape = useRef<HTMLDivElement>(null)
  const box = useRef<HTMLDivElement>(null)
  const size = useRef<{ w: number; h: number } | null>(null)
  const frozen = useRef(false)
  frozen.current = leaving
  const mounted = !gone || present
  useLayoutEffect(() => {
    const el = shape.current, b = box.current
    if (!mounted || !el || !b) { size.current = null; return }
    size.current = { w: b.offsetWidth, h: b.offsetHeight }
    const ro = new ResizeObserver(() => {
      const w = b.offsetWidth, h = b.offsetHeight
      const prev = size.current
      if (!prev || (prev.w === w && prev.h === h) || frozen.current) return
      size.current = { w, h }
      if (still()) return
      const running = el.getAnimations().filter((a) => a.id === 'hud-morph')
      const fw = running.length ? el.offsetWidth : prev.w
      const fh = running.length ? el.offsetHeight : prev.h
      running.forEach((a) => a.cancel())
      const a = el.animate([{ width: `${fw}px`, height: `${fh}px` }, { width: `${w}px`, height: `${h}px` }], { duration: MORPH_MS, easing: EASE })
      a.id = 'hud-morph'
    })
    ro.observe(b)
    return () => ro.disconnect()
  }, [mounted])

  // The page can scroll clear of it while it is there.
  useEffect(() => {
    const doc = document.documentElement
    const el = shape.current
    if (!mounted || !el) { doc.classList.remove('hud-on'); return }
    doc.classList.add('hud-on')
    const ro = new ResizeObserver(() => doc.style.setProperty('--hud-h', `${Math.round(el.getBoundingClientRect().height)}px`))
    ro.observe(el)
    return () => { ro.disconnect(); doc.classList.remove('hud-on') }
  }, [mounted])

  if (!mounted) return null
  const v = present ? { held, aside, note } : last.current
  const heldKey = keyOf(v.held)
  const fixed = leaving && size.current ? { width: size.current.w, height: size.current.h } : undefined
  return (
    <div ref={shape} className={`hud${leaving ? ' out' : ''}`} data-testid="hud" data-holds={v.held?.type === 'claim' ? v.held.id : v.held?.type ?? ''}
      style={fixed} onPointerEnter={() => hud.pause(true)} onPointerLeave={() => hud.pause(false)}>
      <div ref={box} className="hud-in">
        {v.note && <FactView f={v.note} line />}
        <div className="hud-line">
          {v.held && <div className="hud-main" key={heldKey}><HeldView held={v.held} /></div>}
          {v.aside && <AsideView a={v.aside} />}
        </div>
      </div>
    </div>
  )
}

const keyOf = (h: Held | null) => !h ? 'none' : h.type === 'claim' ? `c:${h.id}` : h.type === 'offer' ? `o:${h.offer.id}` : h.type === 'fact' ? `f:${h.fact.id}`
  : h.type === 'next' ? `n:${h.next.id}` : h.type === 'top' ? `t:${h.top.id}` : h.type === 'work' ? `w:${h.work.id}` : h.type === 'rest' ? `r:${h.rest.kind}:${h.rest.id}` : `p:${h.progress.id}`

const DOING: Record<string, string> = { walk: 'Looking', send: 'Coming in', pull: 'Pulling', read: 'Reading' }

/** Something being brought or read shows where it was brought (the drop's rows, the read of
 *  what was brought). When that place is off screen, it is a quiet state here instead. Read
 *  from the page itself, as it changes: no timer, nothing asked of the server. */
function usePageProgress() {
  useEffect(() => {
    let raf = 0
    const away = (el: Element) => { const r = el.getBoundingClientRect(); return r.bottom <= 0 || r.top >= window.innerHeight }
    const look = () => {
      raf = 0
      const rows = Array.from(document.querySelectorAll<HTMLElement>('[data-testid="drop-list"] > [data-state]')).filter((r) => (r.dataset.state ?? '') in DOING)
      if (rows.length && rows.every(away)) {
        const first = rows[0]
        const label = DOING[first.dataset.state ?? ''] ?? 'Reading'
        const name = first.querySelector('[data-testid="drop-name"]')?.textContent ?? ''
        const bar = first.querySelector<HTMLElement>('.dz-prog > i')?.style.width
        const p = rows.length === 1 && bar ? Math.min(1, parseFloat(bar) / 100) : null
        hud.progress('drop', { text: rows.length === 1 ? `${label} ${name}`.trim() : `${label} · ${rows.length}`, p, off: true })
      } else hud.progress('drop', null)
      const b = document.querySelector('[data-testid="brought"][aria-busy="true"]')
      hud.progress('brought', b && away(b) ? { text: 'Reading what you brought', off: true } : null)
    }
    const kick = () => { if (!raf) raf = requestAnimationFrame(look) }
    const mo = new MutationObserver(kick)
    mo.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['data-state', 'aria-busy', 'style'] })
    window.addEventListener('scroll', kick, { passive: true, capture: true })
    window.addEventListener('resize', kick)
    kick()
    return () => {
      mo.disconnect(); cancelAnimationFrame(raf)
      window.removeEventListener('scroll', kick, { capture: true }); window.removeEventListener('resize', kick)
      hud.progress('drop', null); hud.progress('brought', null)
    }
  }, [])
}

function HeldView({ held }: { held: Held }) {
  switch (held.type) {
    case 'claim': return <Host id={held.id} />
    case 'offer': return <OfferView o={held.offer} />
    case 'fact': return <FactView f={held.fact} />
    case 'next': return <NextView n={held.next} />
    case 'top': return <TopView t={held.top} />
    case 'work': return <WorkView w={held.work} />
    case 'rest': return <RestView r={held.rest} />
    default: return <ProgressView p={held.progress} />
  }
}

/** Where a claim draws its own content (dictation, a device asking). */
function Host({ id }: { id: string }) {
  const ref = useCallback((el: HTMLDivElement | null) => hud.host(el ? { id, el } : null), [id])
  return <div className="hud-host" ref={ref} />
}

/** The mark of a thing in the app, as it is drawn where it sits. */
export function ThingMark({ kind, id, name, mark }: { kind: string; id: string; name: string; mark: string | null }) {
  if (mark && mark in PROPOSAL_KIND) return <KindMark kind={mark as keyof typeof PROPOSAL_KIND} size={18} />
  if (kind === 'model') return <Glass name="sparkle" tone="accent" size={16} />
  if (kind === 'project') return <ProjectMark id={id} name={name} size={16} />
  return <Glass name={kind === 'file' ? 'file' : kind === 'session' ? 'message' : 'list'} tone="graphite" size={16} />
}

function FactView({ f, line }: { f: Fact; line?: boolean }) {
  return (
    <div className={`hud-row${line ? ' note' : ''}${f.err ? ' err' : ''}`} data-testid={f.err ? 'toast-error' : 'toast'} role="status" key={f.id}>
      {f.err && <span className="hud-lead"><i className="hud-dot" aria-hidden /></span>}
      <span className="hud-label">{f.text}</span>
      {f.action && (
        <span className="hud-ctl">
          <button type="button" className="btn btn-ghost hud-act" onClick={() => { const a = f.action!; hud.dropFact(f.id); a.run() }}>{f.action.label}</button>
        </span>
      )}
    </div>
  )
}

function NextView({ n }: { n: Next }) {
  return (
    <button type="button" className="hud-row press" onClick={() => { hud.next(null); n.open() }} data-testid="hud-next">
      <span className="hud-lead"><ThingMark kind="proposal" id={n.id} name={n.title} mark={n.kind} /></span>
      <span className="hud-label"><span className="hud-pre">Next</span>{n.title}</span>
    </button>
  )
}

function TopView({ t }: { t: Top }) {
  return (
    <button type="button" className="hud-row press" onClick={() => t.open()} data-testid="hud-top" data-id={t.id}>
      <span className="hud-lead"><ThingMark kind={t.kind === 'model' ? 'model' : 'proposal'} id={t.id} name={t.title} mark={t.kind} /></span>
      <span className="hud-label">{t.title}</span>
    </button>
  )
}

function WorkView({ w }: { w: Work }) {
  const status = w.phase === 'landed' ? 'done' : (w.status as Parameters<typeof StatusRing>[0]['status'])
  return (
    <button type="button" className="hud-row press" onClick={() => { if (w.phase === 'landed') hud.work(null); hud.openTask(w.id) }} data-testid="hud-work" data-phase={w.phase}>
      <span className="hud-lead"><StatusRing status={status} size={14} /></span>
      <span className="hud-label">
        {w.title}
        {w.phase === 'taken' && w.project && <span className="hud-meta">{w.project.name}</span>}
        {w.phase === 'landed' && <span className="hud-meta">Done</span>}
      </span>
    </button>
  )
}

/** At rest, what is in hand: a press talks about it. */
function RestView({ r }: { r: Rest }) {
  const voice = useSharedVoice()
  return (
    <button type="button" className="hud-row press rest" onClick={() => voice?.toggle()} aria-label={`Talk about ${r.name}`} data-testid="hud-hand">
      <span className="hud-lead"><Glass name="mic" tone="accent" size={16} /></span>
      <span className="hud-thing"><ThingMark kind={r.kind} id={r.id} name={r.name} mark={r.mark} /><span className="hud-label">{r.name}</span></span>
    </button>
  )
}

function OfferView({ o }: { o: Offer }) {
  return (
    <div className="hud-row" data-testid="hud-offer">
      <span className="hud-lead"><ArrowDownToLine className="hud-i" aria-hidden /></span>
      <span className="hud-label">{o.text}</span>
      <span className="hud-ctl">
        <button type="button" className="btn btn-primary" onClick={() => { hud.withdraw(o.id); o.action.run() }} data-testid="hud-offer-go">{o.action.label}</button>
        <button type="button" className="icon-btn" onClick={() => hud.withdraw(o.id)} aria-label="Not now" title="Not now" data-testid="hud-offer-not"><X /></button>
      </span>
    </div>
  )
}

function ProgressView({ p }: { p: Progress }) {
  return (
    <div className="hud-row" data-testid="hud-progress" data-id={p.id} role="status">
      <span className="hud-lead">{p.id === 'offline' ? <i className="hud-dot off" aria-hidden /> : <Spin p={p.p} />}</span>
      <span className="hud-label">{p.text}</span>
    </div>
  )
}

/** A small ring: how far, when that is known; turning, when it is not. */
function Spin({ p }: { p?: number | null }) {
  const known = typeof p === 'number'
  return (
    <svg className={`hud-spin${known ? '' : ' turn'}`} viewBox="0 0 16 16" aria-hidden>
      <circle className="tr" cx="8" cy="8" r="6" />
      <circle className="pr" cx="8" cy="8" r="6" pathLength={100} style={{ strokeDashoffset: known ? 100 - Math.round(p * 100) : 72 }} />
    </svg>
  )
}

/** The smallest mark beside what holds it: something rare waiting (press: bring it forward),
 *  the way back to talking, or progress. */
function AsideView({ a }: { a: Aside }) {
  if (a.type === 'progress') {
    return <span className="hud-seg" title={a.progress.text} aria-label={a.progress.text}>{a.progress.id === 'offline' ? <i className="hud-dot off" /> : <Spin p={a.progress.p} />}</span>
  }
  if (a.type === 'doing') {
    const live = a.claim.compact.kind === 'mic' && a.claim.compact.live
    return (
      <button type="button" className={`hud-seg${live ? ' live' : ''}`} onClick={() => hud.focus(null)} aria-label={live ? 'Listening' : 'Dictation'} data-testid="hud-back">
        <Glass name="mic" tone={live ? 'accent' : 'graphite'} size={14} />
      </button>
    )
  }
  const f = a.first
  const marks = 'kind' in f && f.compact.kind === 'ask' ? f.compact.marks : null
  const what = marks ? 'A device is asking' : f.id === 'update' ? 'A newer version' : 'Waiting'
  return (
    <button type="button" className="hud-seg" onClick={() => hud.focus(f.id)} aria-label={what} title={what} data-testid="hud-waiting">
      {marks?.length ? <DeviceMark mark={marks[0]} size={12} /> : <i className="hud-dot accent" />}
    </button>
  )
}

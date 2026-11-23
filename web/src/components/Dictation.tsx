// Talking to the app happens in the one overlay (components/Hud.tsx), apart from the New bar
// (which is for typing). It is something the person is doing now, so it holds the overlay while
// listening or while it holds words, and the overlay morphs with what happens to them:
// - listening: a mark that breathes;
// - hearing: the words, live; the object grows with them;
// - a stretch that decides something waiting separates from the rest and travels to that item,
//   becoming what it did there (the item carries the fact and its undo); the object keeps only
//   what remains;
// - words that match nothing stay and settle in as a draft of a new task, with a send inside
//   the same object. A press puts the caret in the words; nothing goes until it is sent.
// Hearing and placing the words is lib/voice.ts.
import { useEffect, useLayoutEffect, useRef, useState, type MouseEvent as ReactMouseEvent } from 'react'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'
import type { Intent } from '../api/types'
import { voiceLabel, type Phrase, type Voice, type VoiceItem } from '../lib/voice'
import { useToast } from '../lib/toast'
import { useHudClaim } from '../lib/hud'
import { useHand } from '../lib/hand'
import { ThingMark } from './Hud'
import { Glass } from './glass/Glass'

const still = () => typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
const EASE = 'cubic-bezier(0.32, 0.72, 0, 1)'
const SPRING = 'cubic-bezier(0.34, 1.56, 0.64, 1)'
const FLY_MS = 640

export function Dictation({ voice, onSend }: { voice: Voice; onSend: (text: string) => Promise<boolean> }) {
  const toast = useToast()
  const hand = useHand()
  const content = useRef<HTMLDivElement>(null)
  const halo = useRef<HTMLSpanElement>(null)
  const words = useRef<HTMLDivElement>(null)
  const para = useRef<HTMLParagraphElement>(null)
  const draftEl = useRef<HTMLSpanElement>(null)
  const ta = useRef<HTMLTextAreaElement>(null)
  const [editing, setEditing] = useState(false)
  const [sending, setSending] = useState(false)
  const caret = useRef<number | null>(null)
  const editW = useRef(0)
  const sel = useRef<[number, number] | null>(null)
  const typed = useRef<string | null>(null)
  useEffect(() => { if (!voice.draft) setEditing(false) }, [voice.draft])

  // ── what it holds ──
  const [lifted, setLifted] = useState<Set<number>>(() => new Set())
  const placing = voice.phrases.filter((p) => !lifted.has(p.id))
  const liveWords = voice.interim.split(' ').filter(Boolean)
  const draft = voice.draft
  const hearing = placing.length > 0 || liveWords.length > 0 || voice.busy
  // It is something the person is doing now: it holds the one overlay while it has anything.
  const host = useHudClaim('dictation', 'doing', voice.listening || hearing || !!draft.trim(), { kind: 'mic', live: voice.listening })

  // ── the draft: what just gathered settles in where it was said ──
  const prevDraft = useRef(draft)
  const cut = useRef(draft.length)
  const grew = useRef(0)
  if (draft !== prevDraft.current) {
    const appended = !!draft && draft.startsWith(prevDraft.current) && draft.length > prevDraft.current.length && !editing
    cut.current = appended ? prevDraft.current.length : draft.length
    if (appended) grew.current += 1
    prevDraft.current = draft
  }

  // ── a stretch that decided something separates and travels to each item ──
  const byId = useRef<Record<string, VoiceItem>>({})
  byId.current = Object.fromEntries(voice.spoken.map((v) => [v.intent.proposal_id, v]))
  const flown = useRef(new Set<number>())
  const flights = useRef(new Set<() => void>())
  useLayoutEffect(() => {
    const decided = voice.phrases.filter((p) => p.state === 'decided' && !flown.current.has(p.id))
    if (!decided.length) return
    for (const p of decided) {
      flown.current.add(p.id)
      const src = content.current?.querySelector<HTMLElement>(`[data-ph="${p.id}"]`)
      if (!src || still()) continue
      for (const i of p.intents ?? []) {
        const it = byId.current[i.proposal_id]
        const stop = fly(src, i, voiceLabel(i, it?.phase ?? 'committing', it?.review), () => byId.current[i.proposal_id], () => flights.current.delete(stop))
        flights.current.add(stop)
      }
    }
    setLifted((s) => new Set([...s, ...decided.map((p) => p.id)]))
  }, [voice.phrases])
  useEffect(() => { const fs = flights.current; return () => fs.forEach((f) => f()) }, [])

  // Words arriving ripple out of the mark: it is hearing.
  const pulse = useRef(0)
  useEffect(() => {
    if (!voice.interim || still() || !halo.current) return
    const t = performance.now()
    if (t - pulse.current < 200) return
    pulse.current = t
    halo.current.animate([{ transform: 'scale(1)', opacity: 0.45 }, { transform: 'scale(1.5)', opacity: 0 }], { duration: 620, easing: 'ease-out' })
  }, [voice.interim])

  // ── a press puts the caret where it lands ──
  const press = (e: ReactMouseEvent) => {
    if (!draft || e.button !== 0) return
    e.preventDefault()
    caret.current = (draftEl.current && caretIn(draftEl.current, e.clientX, e.clientY)) ?? draft.length
    editW.current = para.current?.getBoundingClientRect().width ?? 0
    setEditing(true)
  }
  useLayoutEffect(() => {
    const t = ta.current
    if (!editing || !t) return
    t.focus({ preventScroll: true })
    const c = Math.min(caret.current ?? t.value.length, t.value.length)
    t.setSelectionRange(c, c)
    sel.current = [c, c]
  }, [editing])
  useLayoutEffect(() => {
    const t = ta.current
    if (!t) return
    t.style.height = '0px'
    t.style.height = `${t.scrollHeight}px`
    // words gathered while the caret is in it: the caret stays where it was
    if (typed.current !== draft && sel.current && document.activeElement === t) t.setSelectionRange(...sel.current)
  }, [editing, draft])
  const keepSel = () => { const t = ta.current; if (t) sel.current = [t.selectionStart, t.selectionEnd] }

  const send = async () => {
    const t = draft.trim()
    if (!t || sending) return
    setSending(true)
    const ok = await onSend(t)
    setSending(false)
    if (!ok) return
    ghost(words.current, 'up')
    setEditing(false)
    voice.takeDraft(t)
  }
  const discard = () => {
    ghost(words.current, 'down')
    setEditing(false)
    const a = voice.about
    const t = voice.discard()
    if (t.trim()) toast.show('Discarded', { action: { label: 'Undo', run: () => voice.restore(t, a) } })
  }

  if (!host) return null
  const at = draft ? voice.about : hand
  const pill = !hearing && !draft
  const pending = (lead: boolean) => (
    <>
      {placing.map((p, k) => <PhraseSpan key={p.id} p={p} lead={lead || k > 0} />)}
      {voice.busy && <span className="dk-ph" data-state="routing">{lead || placing.length ? ' ' : ''}…</span>}
      {liveWords.length > 0 && (
        <span className="dk-live" data-testid="dictation-live">
          {(lead || placing.length > 0 || voice.busy) && ' '}
          {liveWords.map((w, k) => <span key={`${k}:${w}`} className="w">{k ? ' ' : ''}{w}</span>)}
        </span>
      )}
    </>
  )
  return createPortal(
    <div ref={content} className={`dk${pill ? ' pill' : ''}${voice.listening ? ' listening' : ''}`}
      data-testid="dictation" data-listening={String(voice.listening)} role="region" aria-label="Dictation">
        {voice.notice && <p className="dk-note" data-testid="dictation-note">{voice.notice}</p>}
        <div className="dk-row">
          <button type="button" className="dk-orb" onClick={voice.toggle} data-testid="dictation-mic" aria-pressed={voice.listening}
            aria-label={voice.listening ? 'Stop listening' : 'Talk'} title={voice.listening ? 'Stop listening' : 'Talk'}>
            <span ref={halo} className="dk-halo" aria-hidden />
            <Glass name="mic" tone={voice.listening ? 'accent' : 'graphite'} size={16} />
          </button>
          {at && (
            // what the words apply to: the thing in hand (or, once there is a draft, what it is about)
            <span className="hud-thing dk-at" data-testid="dictation-at" title={at.name}>
              <ThingMark kind={at.kind} id={at.id} name={at.name} mark={at.mark} /><span className="hud-label">{at.name}</span>
            </span>
          )}
          {pill ? (voice.listening && <span className="dk-bars" aria-hidden><i /><i /><i /></span>) : (
            <div ref={words} className="dk-words">
              {editing ? (
                <>
                  <textarea ref={ta} className="dk-text dk-edit" data-testid="dictation-draft-edit" value={draft} rows={1} aria-label="New task"
                    style={editW.current ? { width: `${editW.current}px` } : undefined}
                    onChange={(e) => { typed.current = e.target.value; keepSel(); voice.setDraft(e.target.value) }}
                    onSelect={keepSel} onKeyUp={keepSel}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send() }
                      if (e.key === 'Escape') { e.preventDefault(); ta.current?.blur() }
                    }}
                    onBlur={() => { prevDraft.current = draft; cut.current = draft.length; setEditing(false) }} />
                  {(placing.length > 0 || liveWords.length > 0 || voice.busy) && <p className="dk-text dk-next">{pending(false)}</p>}
                </>
              ) : (
                <p ref={para} className="dk-text" onMouseDown={press} tabIndex={draft ? 0 : -1} aria-label={draft ? 'New task' : undefined}
                  onFocus={() => { if (draft) { caret.current = draft.length; editW.current = para.current?.getBoundingClientRect().width ?? 0; setEditing(true) } }}>
                  {draft && (
                    <span ref={draftEl} className="dk-d" data-testid="dictation-draft">
                      {draft.slice(0, cut.current)}
                      {cut.current < draft.length && <span key={grew.current} className="dk-fresh">{draft.slice(cut.current)}</span>}
                    </span>
                  )}
                  {pending(!!draft)}
                </p>
              )}
            </div>
          )}
          {draft.trim() && (
            <div className="dk-acts">
              <button type="button" className="icon-btn" data-testid="dictation-discard" aria-label="Discard" title="Discard"
                onMouseDown={(e) => e.preventDefault()} onClick={discard}><X /></button>
              <button type="button" className={`btn btn-primary${sending ? ' dk-sending' : ''}`} data-testid="dictation-send"
                onMouseDown={(e) => e.preventDefault()} onClick={() => void send()} disabled={sending}>Send</button>
            </div>
          )}
        </div>
    </div>,
    host,
  )
}

function PhraseSpan({ p, lead }: { p: Phrase; lead: boolean }) {
  return <span className="dk-ph" data-ph={p.id} data-state={p.state} data-testid="dictation-phrase">{lead ? ' ' : ''}{p.text}</span>
}

// ── motion ────────────────────────────────────────────────

const smooth = (a: number, b: number, x: number) => { const t = Math.max(0, Math.min(1, (x - a) / (b - a))); return t * t * (3 - 2 * t) }
const inOut = (p: number) => (p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2)
const lerp = (a: number, b: number, t: number) => a + (b - a) * t

/** Where a pressed point falls in the draft's text, as a character offset. */
function caretIn(container: HTMLElement, x: number, y: number): number | null {
  const d = document as Document & {
    caretPositionFromPoint?: (x: number, y: number) => { offsetNode: Node; offset: number } | null
    caretRangeFromPoint?: (x: number, y: number) => Range | null
  }
  let node: Node | null = null
  let off = 0
  const p = d.caretPositionFromPoint?.(x, y)
  if (p) { node = p.offsetNode; off = p.offset } else {
    const r = d.caretRangeFromPoint?.(x, y)
    if (r) { node = r.startContainer; off = r.startOffset }
  }
  if (!node || !container.contains(node)) return null
  let n = 0
  const walk = document.createTreeWalker(container, NodeFilter.SHOW_TEXT)
  for (let t = walk.nextNode(); t; t = walk.nextNode()) {
    if (t === node) return n + off
    n += t.textContent?.length ?? 0
  }
  return null
}

/** The on-screen box of the words an intent was heard from (their first line), and the words. */
function wordsAt(src: HTMLElement, heard: string): { rect: DOMRect; text: string } {
  const full = src.textContent ?? ''
  const h = heard.trim()
  let at = h ? full.toLowerCase().indexOf(h.toLowerCase()) : -1
  let len = h.length
  if (at < 0) { at = Math.max(0, full.search(/\S/)); len = full.trim().length }
  const range = document.createRange()
  let n = 0
  let started = false
  const walk = document.createTreeWalker(src, NodeFilter.SHOW_TEXT)
  for (let t = walk.nextNode(); t; t = walk.nextNode()) {
    const l = t.textContent?.length ?? 0
    if (!started && at <= n + l) { range.setStart(t, at - n); started = true }
    if (started && at + len <= n + l) { range.setEnd(t, at + len - n); break }
    n += l
  }
  const rect = (started ? range.getClientRects()[0] : undefined) ?? src.getClientRects()[0] ?? src.getBoundingClientRect()
  return { rect, text: full.slice(at, at + len) }
}

/** The words that decided an item separate from the object and travel to that item, becoming
 *  its label there. The item's own label waits hidden until they land, then settles. Follows
 *  the item while the page scrolls or unfolds; stops (and fades) the moment it is taken back. */
function fly(src: HTMLElement, i: Intent, label: string, now: () => VoiceItem | undefined, onDone: () => void): () => void {
  const from = wordsAt(src, i.heard)
  const r0 = from.rect
  const el = document.createElement('div')
  el.className = 'dk-fly'
  el.setAttribute('aria-hidden', 'true')
  const w = document.createElement('span')
  w.className = 'dk-fly-w'
  w.textContent = from.text
  const l = document.createElement('span')
  l.className = 'dk-fly-l'
  l.textContent = label
  el.append(w, l)
  document.body.append(el)
  const sel = `[data-proposal-id="${CSS.escape(i.proposal_id)}"] [data-testid="voice-state"] .vbtn`
  let target: HTMLElement | null = null
  let hold: Animation | null = null
  let look = { bg: 'transparent', radius: 6 }
  const t0 = performance.now()
  let raf = 0
  let over = false
  const finish = (landed: boolean) => {
    if (over) return
    over = true
    cancelAnimationFrame(raf)
    hold?.cancel()
    onDone()
    if (landed && target?.isConnected) {
      el.remove()
      target.animate([{ transform: 'scale(0.86)', opacity: 0.5 }, { transform: 'scale(1.05)', opacity: 1, offset: 0.55 }, { transform: 'scale(1)', opacity: 1 }], { duration: 420, easing: SPRING })
      const item = target.closest<HTMLElement>('[data-proposal-id]')
      if (item) {
        const soft = getComputedStyle(document.documentElement).getPropertyValue('--accent-soft').trim() || 'transparent'
        item.animate([{ backgroundColor: soft }, { backgroundColor: getComputedStyle(item).backgroundColor }], { duration: 1000, easing: 'ease-out' })
      }
    } else {
      el.animate([{ opacity: Number(el.style.opacity || 1) }, { opacity: 0 }], { duration: 160, fill: 'forwards' }).onfinish = () => el.remove()
    }
  }
  const step = (t: number) => {
    const it = now()
    if (!it || it.phase === 'undone') { finish(false); return }
    if (!target?.isConnected) {
      target = document.querySelector<HTMLElement>(sel)
      if (target) {
        hold?.cancel()
        hold = target.animate([{ opacity: 0 }, { opacity: 0 }], { duration: FLY_MS * 3, fill: 'forwards' })
        const cs = getComputedStyle(target)
        look = { bg: cs.backgroundColor, radius: parseFloat(cs.borderTopLeftRadius) || 6 }
        l.style.color = cs.color
      }
    }
    const p = Math.min(1, (t - t0) / FLY_MS)
    const e = inOut(p)
    const tr = target?.getBoundingClientRect()
    const vh = window.innerHeight
    const r1 = tr && tr.width
      ? { left: tr.left, top: Math.max(8, Math.min(vh - tr.height - 8, tr.top)), width: tr.width, height: tr.height }
      : { left: window.innerWidth / 2 - 40, top: 64, width: 80, height: 28 }
    const c0x = r0.left + r0.width / 2, c0y = r0.top + r0.height / 2
    const c1x = r1.left + r1.width / 2, c1y = r1.top + r1.height / 2
    const lift = Math.min(80, Math.hypot(c1x - c0x, c1y - c0y) * 0.14)
    const kx = (c0x + c1x) / 2, ky = Math.min(c0y, c1y) - lift
    const x = (1 - e) * (1 - e) * c0x + 2 * (1 - e) * e * kx + e * e * c1x
    const y = (1 - e) * (1 - e) * c0y + 2 * (1 - e) * e * ky + e * e * c1y
    const bw = lerp(r0.width, r1.width, e), bh = lerp(r0.height, r1.height, e)
    el.style.width = `${bw}px`
    el.style.height = `${bh}px`
    el.style.transform = `translate(${x - bw / 2}px, ${y - bh / 2}px)`
    el.style.borderRadius = `${lerp(4, look.radius, e)}px`
    el.style.backgroundColor = `color-mix(in srgb, ${look.bg} ${Math.round(smooth(0.3, 0.8, p) * 100)}%, transparent)`
    w.style.opacity = String(1 - smooth(0.2, 0.62, p))
    l.style.opacity = String(smooth(0.42, 0.86, p))
    if (p < 1) raf = requestAnimationFrame(step)
    else finish(!!target)
  }
  raf = requestAnimationFrame(step)
  return () => finish(false)
}

/** Sent: the words rise off toward the page. Discarded: they drop away. */
function ghost(src: HTMLElement | null, way: 'up' | 'down') {
  if (!src || still()) return
  const field = src.querySelector('textarea')
  const text = field ? field.value : (src.querySelector('.dk-d')?.textContent ?? '')
  const at = (field ?? src.querySelector('.dk-d') ?? src).getBoundingClientRect()
  const g = document.createElement('div')
  g.className = 'dk-ghost dk-text'
  g.setAttribute('aria-hidden', 'true')
  g.textContent = text
  Object.assign(g.style, { left: `${at.left}px`, top: `${at.top}px`, width: `${Math.max(at.width, 40)}px` })
  document.body.append(g)
  const frames = way === 'up'
    ? [{ transform: 'none', opacity: 1, filter: 'blur(0)' }, { transform: 'translateY(-48px) scale(0.97)', opacity: 0, filter: 'blur(4px)' }]
    : [{ transform: 'none', opacity: 1 }, { transform: 'translateY(6px)', opacity: 0 }]
  g.animate(frames, { duration: way === 'up' ? 520 : 200, easing: way === 'up' ? EASE : 'ease-in', fill: 'forwards' }).onfinish = () => g.remove()
}

// Talk to the app. What is heard shows in a surface of its own (components/Dictation.tsx),
// one stretch of speech (between pauses) at a time, and each stretch goes where it belongs:
// - words that decide items waiting here go to those items. The router only directs; each
//   intent commits through the same resolve door as a click after an undo window, or waits
//   for a "yes" when it must;
// - words that match nothing waiting gather into a draft of a new task, sent only when the
//   person sends it.
// Nothing spoken is lost, and nothing spoken acts on its own.
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { api } from '../api/client'
import type { Intent, VoiceConfig } from '../api/types'
import { delegateProposals, hide, refreshAll } from './actions'
import { hud } from './hud'
import type { Hand } from './hand'
import { app as native, appInfo, inApp, type AppKind } from './app'

/** How long a heard decision can be taken back before it commits. */
export const UNDO_MS = 3500
/** Written: the check shows this long before the item leaves and its words dissipate. */
const RESOLVED_MS = 700
/** How long the words take to dissipate. */
export const LEAVE_MS = 520
const UNDONE_MS = 240
/** A stretch that decided something stays (hidden) while its words travel; a spent one fades. */
const DECIDED_MS = 900
const SPENT_MS = 1100
/** Below this the router is guessing: the item waits for a "yes". */
const SURE = 0.6
const HISTORY_MAX = 5
const VISIBLE_MAX = 40

/** heard = waiting for a "yes" · committing = the undo window is running · resolved = written ·
 *  leaving = its words dissipate · undone = taken back (fading). */
export type VoicePhase = 'heard' | 'committing' | 'resolved' | 'leaving' | 'undone'
export type VoiceItem = { intent: Intent; phase: VoicePhase; seq: number; spoken: boolean; review: boolean }
/** A stretch of speech between pauses, while it is being placed. decided = its words go to the
 *  items they decided; spent = a word like "undo" that did its job (or had nothing to do). */
export type Phrase = { id: number; text: string; state: 'routing' | 'decided' | 'spent'; intents?: Intent[] }
export type Outcome = 'matched' | 'none' | 'failed'

type Toaster = { show: (m: string, o?: { action?: { label: string; run: () => void } }) => void; error: (e: unknown) => void }
type Opts = {
  /** Pending proposal ids, on-screen first, folded after. */
  visible: string[]
  focus?: string
  toast: Toaster
  /** The router matched these items (so a folded one can open). */
  onMatch?: (ids: string[]) => void
  /** A result to review: sending it back is what a "no" does to it. */
  review?: (id: string) => boolean
  /** What is at hand: words that become new work are about it. */
  hand?: Hand | null
}

const YES = /^(yes|yep|yeah|yup|confirm|confirmed|do it|go ahead|correct|that'?s right)[.! ]*$/i
const NO = /^(no|nope|cancel|never ?mind)[.! ]*$/i
const UNDO = /^(undo|undo that|scratch that|take that back|wait no|no wait|cancel that)[.! ]*$/i

/** The act a decision stands for, as a fact. Waiting for a "yes", the act itself. */
export function voiceLabel(i: Intent, phase: VoicePhase, review = false): string {
  const wait = phase === 'heard'
  switch (i.action) {
    case 'answer': return i.option_label || i.option || (wait ? 'Answer' : 'Answered')
    case 'later': return 'Later'
    case 'hand_over': return wait ? 'Hand over' : 'Handed over'
    case 'reject': return i.kind === 'scope' ? 'Not doing' : review ? (wait ? 'Send back' : 'Sent back') : wait ? 'Dismiss' : 'Dismissed'
    default: return wait ? 'Accept' : 'Accepted'
  }
}

const clean = (s: string) => s.trim().replace(/\s+/g, ' ')
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)
const SEG = /(?<=[.!?;…])\s+|\n+|\s*(?:\.\.\.|…)\s*/
const norm = (s: string) => s.toLowerCase().replace(/[^\p{L}\p{N}\s']/gu, ' ').replace(/\s+/g, ' ').trim()

/** The breaths of one stretch that no intent was about (a decision, then new work). A single
 *  breath that decided something was all about it; a short naming breath just before a
 *  decided one ("The bumper." "Fine.") belongs to it. */
export function leftover(text: string, intents: Intent[]): string {
  const segs = text.split(SEG).map((s) => (s ?? '').trim()).filter((s) => s.replace(/[\s.,;]/g, ''))
  if (segs.length < 2) return ''
  const heard = intents.map((i) => norm(i.heard)).filter(Boolean)
  const covered = segs.map((s) => { const n = norm(s); return !n || heard.some((h) => h.includes(n) || n.includes(h)) })
  for (let k = 0; k < segs.length - 1; k++) if (!covered[k] && covered[k + 1] && norm(segs[k]).split(' ').length <= 3) covered[k] = true
  return segs.filter((_, k) => !covered[k]).join(' ')
}

type Recognition = {
  continuous: boolean; interimResults: boolean; lang: string
  start: () => void; stop: () => void; abort: () => void
  onresult: ((e: { resultIndex: number; results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void) | null
  onend: (() => void) | null
  onerror: ((e: { error: string }) => void) | null
}
const recognitionCtor = (): (new () => Recognition) | null => {
  const w = window as unknown as Record<string, unknown>
  return (w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null) as (new () => Recognition) | null
}

declare global {
  interface Window {
    /** Test hooks (APP_ENV=test only): the microphone, without one. */
    __sn_test_listen?: () => void
    __sn_test_interim?: (text: string) => void
    __sn_test_heard?: (text: string) => Promise<void>
    __sn_test_transcript?: (text: string) => Promise<void>
    __sn_test_stop?: () => Promise<void>
    /** The update offer the desktop app makes (AppSide), raised without the desktop app. */
    __sn_test_offer?: () => void
  }
}

let seq = 0
let phraseSeq = 0
/** The draft outlives the page that heard it (moving away and back keeps the words). */
let kept = ''
let keptAbout: Hand | null = null

/** Why the microphone can't be used, in a few plain words, for where this page runs: the
 *  desktop app on a Mac or Windows, or a browser. Not yet allowed needs no words: the
 *  system asks the person itself. */
export function micLine(why: 'refused' | 'speech' | 'privacy' | 'none', where: AppKind | 'browser'): string {
  if (why === 'none') return 'No microphone found.'
  if (where === 'mac') {
    return why === 'speech' ? 'Allow second-self under System Settings → Privacy & Security → Speech Recognition.'
      : 'Allow second-self under System Settings → Privacy & Security → Microphone.'
  }
  if (where === 'windows') {
    return why === 'privacy' ? 'Turn on Online speech recognition in Settings → Privacy & security → Speech.'
      : 'Turn on microphone access for desktop apps in Settings → Privacy & security → Microphone.'
  }
  return 'This page isn’t allowed the microphone. Allow it in the browser’s site settings.'
}
const NO_SPEECH = 'This browser can’t turn speech into words.'
const NO_START = 'The microphone didn’t start.'
const NO_WORDS = 'Couldn’t make out the words.'
/** The router could not be asked: the words were kept as a new task instead. */
export const NOT_CHECKED = 'Couldn’t check against Needs you'

export function useVoice(opts: Opts) {
  const o = useRef(opts)
  useEffect(() => { o.current = opts })

  const [cfg, setCfg] = useState<VoiceConfig | null>(null)
  const [all, setAll] = useState<Record<string, VoiceItem>>({})
  const [phrases, setPhrases] = useState<Phrase[]>([])
  const [interim, setInterimState] = useState('')
  const [draft, setDraftState] = useState(kept)
  /** What the draft is about: what was at hand when its first words came (its words may say "this"). */
  const [about, setAboutState] = useState<Hand | null>(keptAbout)
  const [notice, setNotice] = useState<string | null>(null)
  const [listening, setListening] = useState(false)
  const [busy, setBusy] = useState(false)
  /** Counts each time listening stops: the surface puts the send within reach then. */
  const [stops, setStops] = useState(0)

  const live = useRef<Record<string, VoiceItem>>({})
  const timers = useRef(new Map<string, number>())
  const later = useRef(new Set<number>())
  const writing = useRef(new Set<string>())
  const history = useRef<Pick<Intent, 'proposal_id' | 'action' | 'option'>[]>([])
  const phraseRef = useRef<Phrase[]>([])
  const draftRef = useRef(kept)
  const gathered = useRef<string[]>([])
  const interimRef = useRef('')
  const flush = useRef('')
  const chain = useRef<Promise<void>>(Promise.resolve())
  const told = useRef(false)
  const rec = useRef<Recognition | null>(null)
  const recorder = useRef<MediaRecorder | null>(null)
  const wantListen = useRef(false)

  const put = useCallback((next: Record<string, VoiceItem>) => { live.current = next; setAll(next) }, [])
  const drop = useCallback((id: string) => {
    window.clearTimeout(timers.current.get(id)); timers.current.delete(id)
    if (!(id in live.current)) return
    const next = { ...live.current }; delete next[id]; put(next)
  }, [put])
  const setPhase = useCallback((id: string, phase: VoicePhase) => {
    if (live.current[id]) put({ ...live.current, [id]: { ...live.current[id], phase } })
  }, [put])
  const after = useCallback((ms: number, fn: () => void) => {
    const t = window.setTimeout(() => { later.current.delete(t); fn() }, ms)
    later.current.add(t)
  }, [])

  // ── the stretches being placed ──
  const setPh = useCallback((next: Phrase[]) => { phraseRef.current = next; setPhrases(next) }, [])
  const addPhrase = useCallback((text: string) => {
    const id = ++phraseSeq
    setPh([...phraseRef.current, { id, text, state: 'routing' }])
    return id
  }, [setPh])
  const endPhrase = useCallback((id: number, state?: 'decided' | 'spent', intents?: Intent[]) => {
    const gone = () => setPh(phraseRef.current.filter((p) => p.id !== id))
    if (!state) { gone(); return }
    setPh(phraseRef.current.map((p) => (p.id === id ? { ...p, state, intents } : p)))
    after(state === 'decided' ? DECIDED_MS : SPENT_MS, gone)
  }, [after, setPh])

  // ── the draft of a new task ──
  const setAbout = useCallback((h: Hand | null) => { keptAbout = h; setAboutState(h) }, [])
  const writeDraft = useCallback((t: string) => {
    kept = t; draftRef.current = t; setDraftState(t)
    if (!t.trim()) { setNotice(null); setAbout(null) } // the line and the thing were about these words
  }, [setAbout])
  const gather = useCallback((t: string) => {
    const x = draftRef.current.trim()
    gathered.current.push(t.trim())
    if (!x) setAbout(o.current.hand ?? null)
    writeDraft(x ? `${x} ${t.trim()}` : cap(t.trim()))
  }, [setAbout, writeDraft])
  /** Typed into the draft: the spoken parts are no longer known apart. */
  const setDraft = useCallback((t: string) => { gathered.current = []; writeDraft(t) }, [writeDraft])
  /** After a send: what was sent goes; words gathered meanwhile stay. */
  const takeDraft = useCallback((sent: string) => {
    const d = draftRef.current.trim()
    gathered.current = []
    writeDraft(d.startsWith(sent) ? cap(d.slice(sent.length).trim()) : '')
    setNotice(null)
  }, [writeDraft])
  const discard = useCallback(() => {
    const t = draftRef.current
    gathered.current = []
    writeDraft('')
    setNotice(null)
    return t
  }, [writeDraft])
  const restore = useCallback((t: string, a?: Hand | null) => {
    const x = draftRef.current.trim()
    writeDraft(x ? `${t.trim()} ${x}` : t)
    if (a !== undefined) setAbout(a)
  }, [setAbout, writeDraft])
  const setInterim = useCallback((t: string) => { interimRef.current = t; setInterimState(t) }, [])

  useEffect(() => {
    let alive = true
    api.voiceConfig().then((c) => { if (alive) setCfg(c) }).catch(() => { if (alive) setCfg({ server_stt: false, test_hooks: false }) })
    return () => { alive = false }
  }, [])

  // ── deciding ──
  const commit = useCallback(async (id: string) => {
    const it = live.current[id]
    if (!it || it.phase !== 'committing') return
    timers.current.delete(id)
    writing.current.add(id)
    const { intent } = it
    try {
      if (intent.action === 'hand_over') {
        const r = await delegateProposals([id], o.current.toast)
        if (!r?.resolved.some((x) => x.proposal_id === id)) { drop(id); return }
      } else if (intent.action === 'later') await api.later(id)
      else {
        await api.resolve(id, {
          decision: intent.action,
          ...(intent.action === 'answer' && intent.option ? { answer: intent.option } : null),
          ...(intent.destination ? { destination: intent.destination } : null),
          ...(intent.note ? { note: intent.note } : null),
          via: 'voice',
        })
      }
      if (!live.current[id]) return
      setPhase(id, 'resolved')
      // written and under way: the item leaves, and its words dissipate
      timers.current.set(id, window.setTimeout(() => {
        setPhase(id, 'leaving'); hide(id); refreshAll()
        timers.current.set(id, window.setTimeout(() => drop(id), LEAVE_MS))
      }, RESOLVED_MS))
    } catch (e) {
      drop(id)
      o.current.toast.error(e)
      refreshAll()
    } finally {
      writing.current.delete(id)
    }
  }, [drop, setPhase])

  const arm = useCallback((id: string) => {
    const it = live.current[id]
    if (!it) return
    window.clearTimeout(timers.current.get(id))
    put({ ...live.current, [id]: { ...it, phase: 'committing' } })
    history.current = [...history.current, { proposal_id: id, action: it.intent.action, option: it.intent.option }].slice(-HISTORY_MAX)
    timers.current.set(id, window.setTimeout(() => void commit(id), UNDO_MS))
  }, [commit, put])

  const takeBack = useCallback((id: string) => {
    history.current = history.current.filter((h) => h.proposal_id !== id)
    window.clearTimeout(timers.current.get(id))
    setPhase(id, 'undone')
    timers.current.set(id, window.setTimeout(() => drop(id), UNDONE_MS))
  }, [drop, setPhase])

  /** Take back the newest waiting-or-counting item (or the one named). Nothing was written yet. */
  const undo = useCallback((id?: string) => {
    const open = Object.values(live.current).filter((x) => x.phase === 'heard' || x.phase === 'committing').sort((a, b) => b.seq - a.seq)
    const target = id ?? open[0]?.intent.proposal_id
    const it = target ? live.current[target] : undefined
    if (!target || !it || (it.phase !== 'heard' && it.phase !== 'committing') || writing.current.has(target)) return false
    takeBack(target)
    return true
  }, [takeBack])

  /** "Yes" for an item that was waiting: its siblings from the same remark (an either/or) go. */
  const confirm = useCallback((id: string) => {
    const it = live.current[id]
    if (!it || it.phase !== 'heard') return
    if (it.intent.ambiguous) {
      for (const x of Object.values(live.current)) {
        if (x !== it && x.phase === 'heard' && x.intent.ambiguous && x.intent.heard === it.intent.heard) takeBack(x.intent.proposal_id)
      }
    }
    arm(id)
  }, [arm, takeBack])

  /** yes / no / undo said on their own. null: not one of those words. */
  const command = useCallback((text: string, spoken: boolean): { did: boolean; intents?: Intent[] } | null => {
    const waiting = Object.values(live.current).filter((x) => x.phase === 'heard')
    if (UNDO.test(text) || (NO.test(text) && !waiting.length)) {
      if (undo()) return { did: true }
      // nothing to take back: "scratch that" takes the last words gathered
      const last = spoken ? gathered.current.pop() : undefined
      const d = draftRef.current.trim()
      if (last) {
        const at = d.toLowerCase().lastIndexOf(last.toLowerCase())
        if (at >= 0 && at + last.length === d.length) { writeDraft(d.slice(0, at).trim()); return { did: true } }
      }
      return { did: false }
    }
    if (waiting.length && YES.test(text)) {
      if (waiting.length !== 1) return { did: false }
      confirm(waiting[0].intent.proposal_id)
      return { did: true, intents: [waiting[0].intent] }
    }
    if (waiting.length && NO.test(text)) { waiting.forEach((w) => takeBack(w.intent.proposal_id)); return { did: true } }
    if (YES.test(text)) return { did: false }
    return null
  }, [confirm, takeBack, undo, writeDraft])

  /** Ask the router which items waiting here a remark decides. null: it could not be asked. */
  const route = useCallback(async (text: string): Promise<Intent[] | null> => {
    const { visible, focus } = o.current
    try {
      const r = await api.copilotRoute({ text, visible: visible.slice(0, VISIBLE_MAX), ...(focus ? { focus } : null), history: history.current })
      told.current = false
      return r.intents.filter((i) => {
        const ph = live.current[i.proposal_id]?.phase
        return visible.includes(i.proposal_id) && ph !== 'resolved' && ph !== 'leaving' && !writing.current.has(i.proposal_id)
      })
    } catch {
      return null
    }
  }, [])

  const apply = useCallback((intents: Intent[], spoken: boolean) => {
    const next = { ...live.current }
    for (const i of intents) {
      window.clearTimeout(timers.current.get(i.proposal_id))
      next[i.proposal_id] = { intent: i, phase: 'heard', seq: ++seq, spoken, review: !!o.current.review?.(i.proposal_id) }
    }
    put(next)
    o.current.onMatch?.(intents.map((i) => i.proposal_id))
    for (const i of intents) if (!i.needs_confirm && !i.ambiguous && i.confidence >= SURE) arm(i.proposal_id)
  }, [arm, put])

  /** A typed remark (the New bar's ">"). It decides what it matches; it never becomes a draft. */
  const say = useCallback(async (raw: string): Promise<Outcome> => {
    const text = clean(raw)
    if (!text) return 'none'
    const c = command(text, false)
    if (c) return c.did ? 'matched' : 'none'
    const r = await route(text)
    if (!r) return 'failed'
    if (!r.length) return 'none'
    apply(r, false)
    return 'matched'
  }, [apply, command, route])

  /** One stretch of speech, final. Stretches are placed in the order they were said. */
  const hear = useCallback((raw: string): Promise<void> => {
    const text = clean(raw)
    if (!text) return chain.current
    const id = addPhrase(text)
    const run = async () => {
      try {
        const c = command(text, true)
        if (c) { endPhrase(id, c.intents?.length ? 'decided' : 'spent', c.intents); return }
        // with nothing waiting, nobody is asked
        if (!o.current.visible.length) { endPhrase(id); gather(text); return }
        const r = await route(text)
        if (!r) {
          endPhrase(id); gather(text)
          if (!told.current) { told.current = true; setNotice(NOT_CHECKED) }
          return
        }
        if (!r.length) { endPhrase(id); gather(text); return }
        apply(r, true)
        endPhrase(id, 'decided', r)
        const rest = leftover(text, r)
        if (rest) gather(rest)
      } catch {
        endPhrase(id); gather(text)
      }
    }
    chain.current = chain.current.then(run)
    return chain.current
  }, [addPhrase, apply, command, endPhrase, gather, route])

  // An item that left the queue some other way (clicked, delegated) takes its voice state with it.
  const visibleKey = opts.visible.join(',')
  useEffect(() => {
    for (const id of Object.keys(live.current)) {
      const ph = live.current[id].phase
      if ((ph === 'heard' || ph === 'committing') && !writing.current.has(id) && !o.current.visible.includes(id)) drop(id)
    }
  }, [visibleKey, drop])

  // ── hearing ──
  // In the desktop app on Windows the system's own dictation hears (its web view has no
  // speech recognition); elsewhere the page's own. A page on a plain-http network address
  // can't have the microphone at all, so it shows none.
  const [where, setWhere] = useState<AppKind | 'browser'>('browser')
  useEffect(() => { if (inApp()) void appInfo().then((i) => { if (i) setWhere(i.kind) }) }, [])
  const nativeVoice = where === 'windows'
  const serverStt = !!cfg?.server_stt
  const secure = typeof window === 'undefined' || window.isSecureContext !== false
  const supported = !!cfg && (nativeVoice || (secure && (serverStt ? typeof MediaRecorder !== 'undefined' && !!navigator.mediaDevices?.getUserMedia : !!recognitionCtor())))

  /** Words still showing as heard are placed like any other stretch: stopping never drops them. */
  const flushNow = useCallback(() => {
    const t = flush.current || interimRef.current
    flush.current = ''
    setInterim('')
    if (t.trim()) void hear(t)
  }, [hear, setInterim])

  const stop = useCallback(() => {
    const was = wantListen.current
    if (nativeVoice && was) void native.voiceStop().catch(() => undefined)
    wantListen.current = false
    setListening(false)
    if (was) setStops((n) => n + 1)
    const r = rec.current
    rec.current = null
    flush.current = interimRef.current
    if (r) { try { r.stop() } catch { flushNow() } } // its last words arrive, or onend places what was showing
    else flushNow()
    if (recorder.current && recorder.current.state !== 'inactive') recorder.current.stop()
  }, [flushNow, nativeVoice])

  const start = useCallback(async () => {
    if (wantListen.current) return
    wantListen.current = true
    setInterim('')
    if (nativeVoice) {
      // one spoken line, heard by the system; the next press stops it early
      setListening(true)
      try {
        const r = await native.voiceListen()
        if (wantListen.current) setStops((n) => n + 1)
        wantListen.current = false
        setListening(false)
        await hear(r?.text ?? '')
      } catch (e) {
        wantListen.current = false
        setListening(false)
        const w = String((e as Error)?.message ?? e)
        if (w === 'privacy' || w === 'microphone' || w === 'no_microphone') {
          o.current.toast.show(micLine(w === 'privacy' ? 'privacy' : w === 'no_microphone' ? 'none' : 'refused', where))
        } else o.current.toast.show(NO_START)
      }
      return
    }
    if (serverStt) {
      // The server transcribes: record until the mic is toggled off, then send the one clip.
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
        const mr = new MediaRecorder(stream)
        const chunks: Blob[] = []
        mr.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data) }
        mr.onstop = async () => {
          stream.getTracks().forEach((t) => t.stop())
          recorder.current = null
          if (!chunks.length) return
          setBusy(true)
          try {
            const { text } = await api.transcribe(new Blob(chunks, { type: mr.mimeType || 'audio/webm' }))
            setBusy(false)
            await hear(text ?? '')
          } catch { setBusy(false); o.current.toast.show(NO_WORDS) }
        }
        recorder.current = mr
        mr.start()
        setListening(true)
      } catch (e) {
        wantListen.current = false
        const n = e instanceof Error ? e.name : ''
        if (n === 'NotAllowedError' || n === 'SecurityError') o.current.toast.show(micLine('refused', where))
        else if (n === 'NotFoundError' || n === 'OverconstrainedError') o.current.toast.show(micLine('none', where))
        else o.current.toast.show(NO_START)
      }
      return
    }
    const Ctor = recognitionCtor()
    if (!Ctor) { wantListen.current = false; return }
    const r = new Ctor()
    r.continuous = true
    r.interimResults = true
    r.lang = navigator.language || 'en-US'
    r.onresult = (e) => {
      let words = ''
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const res = e.results[i]
        if (res.isFinal) { flush.current = ''; void hear(res[0].transcript) } else words += res[0].transcript
      }
      setInterim(words)
    }
    r.onerror = (e) => {
      if (e.error === 'not-allowed') { o.current.toast.show(micLine('refused', where)); stop() }
      else if (e.error === 'service-not-allowed') { o.current.toast.show(micLine('speech', where)); stop() }
      else if (e.error === 'audio-capture') { o.current.toast.show(micLine('none', where)); stop() }
      else if (e.error === 'network' || e.error === 'language-not-supported') { o.current.toast.show(NO_SPEECH); stop() }
    }
    // The browser ends recognition after a pause; keep hearing until the mic is toggled off.
    // Words it showed but never finalised are placed, never dropped.
    r.onend = () => {
      if (wantListen.current && rec.current === r) {
        if (interimRef.current) { flush.current = interimRef.current; flushNow() }
        try { r.start() } catch { stop() }
        return
      }
      flushNow()
    }
    rec.current = r
    try { r.start(); setListening(true) } catch { stop() }
  }, [flushNow, hear, nativeVoice, serverStt, setInterim, stop, where])

  const toggle = useCallback(() => { if (wantListen.current) stop(); else void start() }, [start, stop])

  // Test hooks: the microphone without one. Only when the server says so (APP_ENV=test).
  useEffect(() => {
    if (!cfg?.test_hooks) return
    const listen = () => { if (!wantListen.current) { wantListen.current = true; setListening(true) } }
    window.__sn_test_listen = listen
    window.__sn_test_interim = (t: string) => { listen(); setInterim(t) }
    window.__sn_test_heard = (t: string) => { flush.current = ''; setInterim(''); return hear(t) }
    window.__sn_test_transcript = window.__sn_test_heard
    window.__sn_test_stop = () => { stop(); return chain.current }
    window.__sn_test_offer = () => hud.offer({ id: 'update', text: 'A newer version is ready', action: { label: 'Update', run: () => undefined } })
    return () => {
      delete window.__sn_test_listen; delete window.__sn_test_interim; delete window.__sn_test_heard
      delete window.__sn_test_transcript; delete window.__sn_test_stop; delete window.__sn_test_offer
    }
  }, [cfg, hear, setInterim, stop])

  useEffect(() => {
    const ts = timers.current
    const ls = later.current
    return () => {
      wantListen.current = false
      try { rec.current?.abort() } catch { /* gone */ }
      if (recorder.current && recorder.current.state !== 'inactive') recorder.current.stop()
      ts.forEach((t) => window.clearTimeout(t))
      ls.forEach((t) => window.clearTimeout(t))
    }
  }, [])

  /** What each item shows of a spoken decision (taken back or gone: nothing). */
  const items = useMemo(() => {
    const out: Record<string, VoiceItem> = {}
    for (const [k, v] of Object.entries(all)) if (v.phase === 'heard' || v.phase === 'committing' || v.phase === 'resolved') out[k] = v
    return out
  }, [all])
  /** Decisions that came from the microphone, oldest first: the surface shows them. */
  const spoken = useMemo(() => Object.values(all).filter((v) => v.spoken).sort((a, b) => a.seq - b.seq), [all])
  const open = listening || busy || !!interim || phrases.length > 0 || !!draft.trim() || spoken.length > 0

  return {
    supported, listening, busy, toggle, stop, say, undo, confirm, items, spoken, interim, phrases,
    draft, about, setDraft, takeDraft, discard, restore, notice, open, stops,
  }
}

export type Voice = ReturnType<typeof useVoice>

// ── one voice for the whole app: it follows the person from page to page ──
let shared: Voice | null = null
const voiceSubs = new Set<() => void>()
const matchSubs = new Set<(ids: string[]) => void>()
/** The one instance (components/Companion.tsx) says it is there. */
export function publishVoice(v: Voice | null) {
  if (shared === v) return
  shared = v
  voiceSubs.forEach((f) => f())
}
export const useSharedVoice = () => useSyncExternalStore((f) => { voiceSubs.add(f); return () => { voiceSubs.delete(f) } }, () => shared)
/** Items a remark matched (a page with them folded away can open them). */
export const voiceMatched = (ids: string[]) => matchSubs.forEach((f) => f(ids))
export function onVoiceMatch(fn: (ids: string[]) => void) { matchSubs.add(fn); return () => { matchSubs.delete(fn) } }

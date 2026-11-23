// Agent sessions brought, read again: by computer (a Section on Files), then project (a Row;
// Home's "What you brought" opens the same rows), then the session itself, opened in place as
// a page of who said what, in the part that was brought (anything that looked like a key was
// masked before it was kept). A project can be left out (not relevant: nothing of it is read)
// or put back; nothing is deleted either way.
// Bringing them from this computer is one press wherever the page runs (`thisComputer`):
// on the computer that runs the server, the server reads its own; in the desktop app on
// another computer, the app reads them (it asked the person once); in a browser, the
// person picks the folder (sessions.ts). What a press did is said once, in the overlay.
import { useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import { api } from '../../api/client'
import type { BroughtPiece, SessionComputer, SessionFull, SessionRow, SessionsAdded } from '../../api/types'
import { refresh, usePoll } from '../../lib/poll'
import { useToast } from '../../lib/toast'
import { pluralize } from '../../lib/format'
import { app, appInfo, bringSessionsAgain, inApp, nameThisComputer, onServersComputer } from '../../lib/app'
import { os } from '../../lib/feel'
import { Button, Row, Section, Sheet, type Verb } from '../../kit'
import { Doc } from '../../kit/forms/Doc'
import { useLearn } from '../learn/LearnButton'
import { canPickFolder, pickSessions, sessionsOfInput } from './files'
import { sessionTexts } from './sessions'

// ── this computer ──

/** Where this page runs, for bringing this computer's agent sessions. */
export type Here =
  /** the computer that runs the server: it reads its own */ | { how: 'server'; key: string; name: string }
  /** the desktop app on another computer: the app reads them */ | { how: 'app'; key: string; name: string }
  /** a browser: the person picks the folder */ | { how: 'browser' }

/** A computer's sessions key, as the server makes it (history.key_of). */
const keyOf = (machine: string) =>
  `agent_sessions:${machine.toLowerCase().replace(/[^\p{L}\p{N}\p{M}_]+/gu, '-').replace(/^-+|-+$/g, '').slice(0, 60)}`
/** A computer's own name, without what the server says around it. */
export const machineOf = (name: string) => name.replace(/^Agent sessions (from|on) /, '')

let hereP: Promise<Here> | null = null
export const thisComputer = () => (hereP ??= (async (): Promise<Here> => {
  if (await onServersComputer()) {
    const h = await api.onboardingHistory().catch(() => null)
    if (h?.sessions) return { how: 'server', key: h.sessions.key, name: machineOf(h.sessions.name) }
  }
  if (inApp()) {
    const i = await appInfo()
    if (i?.name) return { how: 'app', key: keyOf(i.name), name: i.name }
  }
  return { how: 'browser' }
})())

export function useThisComputer(): Here | null {
  const [h, setH] = useState<Here | null>(null)
  useEffect(() => { let live = true; void thisComputer().then((x) => { if (live) setH(x) }); return () => { live = false } }, [])
  return h
}

/** Which folder to pick, in a browser. */
const PICK_HINT = os === 'mac' ? ' Press ⌘⇧. in the picker to see it.' : ''
export const WHICH_FOLDER = `Choose the folder your agent keeps in your home folder; its name starts with a dot.${PICK_HINT}`

/** What a bring did, in a few words. */
export function addedSaid(a?: SessionsAdded | null): string {
  if (!a) return ''
  const fresh = a.new + a.grown
  return fresh ? [`${fresh} new`, a.again ? `${a.again} already here` : ''].filter(Boolean).join(', ') : 'Already here'
}

export type Bring = { busy: boolean; said: string; failed: string; done: boolean; run: () => void; input: ReactNode }

/** The one press that brings this computer's agent sessions in, for where the page runs.
 *  Never a duplicate (each session is kept once); a project left out stays left out. */
export function useBring(here: Here | null, after?: () => void, forKey?: string): Bring {
  const [busy, setBusy] = useState(false)
  const [said, setSaid] = useState('')
  const [failed, setFailed] = useState('')
  const [done, setDone] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const landed = (a?: SessionsAdded | null) => {
    refresh('agent-sessions'); refresh('brought'); refresh(/^sessions:/)
    setSaid(addedSaid(a)); setDone(true); after?.()
  }
  const why = (e: unknown) => { const m = String((e as Error)?.message ?? e); if (!/not now/i.test(m)) setFailed(m) }
  const sendTexts = async (texts: string[]) => { landed((await api.addAgentSessions(texts, forKey)).added) }
  const run = async () => {
    if (!here || busy) return
    setFailed(''); setSaid('')
    if (here.how === 'browser') {
      if (!canPickFolder()) { input.current?.click(); return }
      const got = await pickSessions()
      if (!got) return
      if (!got.found) { setFailed('No agent sessions in that folder'); return }
      setBusy(true)
      try { await sendTexts(await sessionTexts(got.found.files)) } catch (e) { why(e) } finally { setBusy(false) }
      return
    }
    setBusy(true)
    try {
      if (here.how === 'server') landed((await api.readSessions()).added)
      else {
        await nameThisComputer()
        const body = await app.sessionsRead()
        if (!body) return
        const r = await api.addAgentSessionsBody(body)
        await app.sessionsSent()
        landed(r.added)
      }
    } catch (e) { why(e) } finally { setBusy(false) }
  }
  const fromInput = async (el: HTMLInputElement) => {
    const list = Array.from(el.files ?? [])
    el.value = ''
    if (!list.length) return
    setBusy(true)
    try {
      const s = await sessionsOfInput(list)
      if (!s) setFailed('No agent sessions in that folder')
      else await sendTexts(await sessionTexts(s.files))
    } catch (e) { why(e) } finally { setBusy(false) }
  }
  return {
    busy, said, failed, done, run: () => { void run() },
    input: <input ref={input} type="file" multiple hidden {...({ webkitdirectory: '', directory: '' } as Record<string, string>)}
      onChange={(e) => { void fromInput(e.target) }} data-testid="sessions-folder-input" />,
  }
}

/** Sessions of this computer counted before they were kept one by one: brought in again
 *  once, behind, when a page that shows them opens in the desktop app (after the person's
 *  yes, never on a clock). */
export function useSessionsAgain(rows: { key: string; count: number; stored?: number }[] | undefined) {
  const here = useThisComputer()
  const key = here?.how === 'app' && rows?.some((r) => r.key === here.key && (r.stored ?? 0) < r.count) ? here.key : null
  useEffect(() => {
    const on = key ? bringSessionsAgain() : null
    if (!on || !key) return
    behind.set(key)
    void on.finally(() => behind.set(null))
  }, [key])
}

/** The computer whose sessions are coming in behind right now (its press shows it busy). */
const behind = (() => {
  let now: string | null = null
  const subs = new Set<() => void>()
  return {
    get: () => now,
    set: (k: string | null) => { now = k; subs.forEach((f) => f()) },
    sub: (f: () => void) => { subs.add(f); return () => { subs.delete(f) } },
  }
})()

/** The press, as a Button: "Bring in" (a folder to choose, in a browser); what it did is
 *  said once in the overlay ("Already here", "3 new"). */
export function BringIn({ b, here, testid = 'sessions-bring' }: { b: Bring; here: Here; testid?: string }) {
  const toast = useToast()
  const told = useRef('')
  useEffect(() => {
    const now = b.failed || (b.done ? b.said : '')
    if (now && now !== told.current) toast.show(now, b.failed ? { err: true } : undefined)
    told.current = now
  }, [b.failed, b.done, b.said, toast])
  return <><Button busy={b.busy} onClick={b.run} testid={testid}>{here.how === 'browser' ? 'Choose folder' : 'Bring in'}</Button>{b.input}</>
}

/** A computer's press, where this page can bring its sessions: always on this computer;
 *  in a browser, on a computer whose sessions cannot all be read here yet. */
export function BringAgain({ c }: { c: { key: string; name: string; count: number; stored?: number } }) {
  const here = useThisComputer()
  const b = useBring(here, undefined, c.key)
  const coming = useSyncExternalStore(behind.sub, behind.get) === c.key
  if (!here) return null
  const mine = here.how === 'browser' ? c.count - (c.stored ?? 0) > 0 : here.key === c.key
  if (!mine) return null
  return <BringIn b={{ ...b, busy: b.busy || coming }} here={here} testid="sessions-bring-again" />
}

// ── reading them ──

const year = new Date().getFullYear()
/** A day as a person says it: "Nov 21", with the year when it is not this one. */
export function dayOf(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso.length === 10 ? `${iso}T12:00:00` : iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', ...(d.getFullYear() !== year ? { year: 'numeric' } : {}) })
}
const spanOf = (p: BroughtPiece) => (p.from && p.to ? (p.from === p.to ? dayOf(p.from) : `${dayOf(p.from)} – ${dayOf(p.to)}`) : '')

/** Who said what, as a page: each turn under You or Agent. */
const said = (s: SessionFull) => s.turns.filter((t) => t.text?.trim())
  .map((t) => `### ${t.role === 'user' ? 'You' : 'Agent'}\n\n${t.text.trim()}`).join('\n\n')

/** One session, opened in place: the page, and its one verb (learn the chore it did). */
export function SessionSheet({ id, onClose }: { id: string; onClose?: () => void }) {
  const [s, setS] = useState<SessionFull | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let live = true
    setS(null); setFailed(false)
    api.agentSession(id).then((x) => { if (live) setS(x) }).catch(() => { if (live) setFailed(true) })
    return () => { live = false }
  }, [id])
  const learn = useLearn(s && !s.cut ? s.id : null)
  const close: Verb | null = onClose ? { label: 'Close', run: onClose, testid: 'session-close' } : null
  const verbs = [learn, close].filter((v): v is Verb => !!v)
  if (failed) return <Sheet text="Could not open this session." verbs={verbs} />
  if (!s) return null
  return (
    <Sheet show={<div data-testid="session-read"><Doc text={said(s)} /></div>}
      text={s.cut ? 'The rest of this session was not brought.' : null} verbs={verbs} />
  )
}

/** A project's sessions from one computer, newest first; each opens in place. */
function Sessions({ machine, project }: { machine: string; project: string }) {
  const { data, error } = usePoll<{ sessions: SessionRow[] }>(`sessions:${machine}:${project}`, () => api.agentSessionList(machine, project), 30000)
  const [open, setOpen] = useState<string | null>(null)
  if (!data) return error ? <p className="k-empty">Could not load these.</p> : null
  return (
    <div data-testid="session-list">
      {data.sessions.map((s) => (
        <Row key={s.id} testid="brought-session" title={s.title || s.opener || 'Untitled session'} facts={[dayOf(s.started_at)]}
          open={open === s.id} onOpen={() => setOpen((o) => (o === s.id ? null : s.id))}>
          <SessionSheet id={s.id} />
        </Row>
      ))}
    </div>
  )
}

/** One project of a computer's sessions: its name, how many, when, its one verb (Leave out
 *  or Put back); it opens to its sessions. */
export function Project({ machine, p, busy, onSet }: {
  machine: string; p: BroughtPiece; busy?: boolean; onSet?: (id: string, name: string, relevant: boolean) => void
}) {
  const [open, setOpen] = useState(false)
  const can = !!p.key && (p.stored ?? 0) > 0 && !p.off
  const verb: Verb | undefined = p.id && onSet
    ? { label: p.off ? 'Put back' : 'Leave out', busy, run: () => onSet(p.id!, p.name, p.off), testid: p.off ? 'brought-piece-back' : 'brought-piece-out' }
    : undefined
  return (
    <Row mark={null} testid="session-project-open" title={<span data-testid="brought-piece-name">{p.name}</span>}
      facts={[p.off ? 'Left out' : pluralize(p.count, 'session'), spanOf(p)]} verb={verb}
      open={open && can} onOpen={can ? () => setOpen((o) => !o) : undefined} attrs={{ 'data-off': p.off ? 'true' : undefined }}>
      <Sheet show={<Sessions machine={machine} project={p.key!} />} />
    </Row>
  )
}

/** Leave out / put back a piece of what was brought, with the undo a person expects. */
export function useRelevant(after?: () => void) {
  const toast = useToast()
  const [busy, setBusy] = useState<string | null>(null)
  const set = async (id: string, name: string, relevant: boolean): Promise<void> => {
    setBusy(id)
    try {
      await api.broughtRelevant(id, relevant)
      if (!relevant) toast.show(`Left out ${name}`, { action: { label: 'Put back', run: () => { void set(id, name, true) } } })
    } catch (e) { toast.error(e) } finally {
      setBusy(null)
      refresh('brought'); refresh('agent-sessions'); after?.()
    }
  }
  return { busy, set }
}

/** One computer's sessions, by project (newest work first): a Section on Files. Without
 *  sessions yet (this computer, before its first press), it says so. */
export function Computer({ c, title, control, empty }: { c?: SessionComputer; title: string; control?: ReactNode; empty?: string }) {
  const { busy, set } = useRelevant()
  const projects = [...(c?.projects ?? [])].sort((a, b) => (b.to ?? '').localeCompare(a.to ?? '') || b.count - a.count)
  return (
    <Section title={title} mark="bot" count={c?.count} control={control} empty={empty} testid="session-computer">
      {projects.map((p, i) => (
        <Project key={p.key ?? `${p.name}-${i}`} machine={c!.key} p={p} busy={busy === p.id} onSet={(id, name, r) => { void set(id, name, r) }} />
      ))}
    </Section>
  )
}

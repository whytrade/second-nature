// The overlay's companion side on every signed-in screen (mounted by AppSide, inside the
// page): it follows what the person is doing and tells the overlay (lib/hud.ts) only what
// saves them something. From what the app already polls (Home's own data), no new clock:
//   - talking: the one voice for the whole app; what is said applies to what is in hand
//     (lib/hand.ts), and words that are new work are about it
//   - work given (typed in the New bar or said and sent): where it went, how it is going,
//     and when it lands, one press to open it
//   - the one thing that matters most: no model connected, else the first thing waiting
//   - after a decision: the next one waiting in the same project, offered once
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import type { Home as HomeT, Proposal, TaskRow } from '../api/types'
import { useHidden } from '../lib/actions'
import { bringNewSessions } from '../lib/app'
import { followHand, kickHand, useHand, type Hand } from '../lib/hand'
import { hud } from '../lib/hud'
import { useOpenTask } from '../lib/nav'
import { refresh, usePoll } from '../lib/poll'
import { plainError, useToast } from '../lib/toast'
import { publishVoice, useVoice, voiceMatched } from '../lib/voice'
import { useSession } from '../lib/session'
import { unset, useLlm } from '../pages/settings/Model'
import { Dictation } from './Dictation'

const TAKEN_MS = 4500
const LANDED_MS = 9000

/** The line that says what new work is about, under its words (they may say "this"). */
const aboutLine = (h: Hand) => `${h.kind === 'file' ? 'File' : h.kind === 'session' ? 'Session' : h.kind === 'project' ? 'Project' : 'About'}: ${h.name}`

let watched: { task: TaskRow; at: number } | null = null

/** New work, typed or said: the one way in (the same door as the New bar always used). */
export async function giveWork(text: string, about?: Hand | null): Promise<boolean> {
  bringNewSessions() // new agent sessions from this computer go in behind the task (the app only)
  try {
    // "…from this": the task says what "this" is; the line under it says where it rests
    const named = about ? text.replace(/\b(this|that|it)([.!?]?)$/i, (_, __, end: string) => `${about.name}${end}`) : text
    const r = await api.inbound(about ? `${named}\n${aboutLine(about)}` : text)
    if (r.task) {
      watched = { task: r.task, at: Date.now() }
      hud.work({ id: r.task.id, ref: r.task.ref, title: r.task.title, project: r.task.project, status: r.task.status, phase: 'taken' })
    } else if (r.proposal) hud.fact(`Proposed · ${r.proposal.title}`)
    else hud.fact('Sent')
    refresh('home'); refresh('projects')
    return true
  } catch (e) {
    hud.fact(plainError(e), { err: true })
    return false
  }
}

export function Companion() {
  const toast = useToast()
  const { data } = usePoll<HomeT>('home', api.home)
  const hidden = useHidden()
  const hand = useHand()
  const loc = useLocation()
  const nav = useNavigate()
  const openTask = useOpenTask()
  const { me } = useSession()
  const owner = me?.user.role === 'owner'
  const llm = useLlm(owner)
  const noModel = owner && unset(llm)

  useEffect(() => { followHand() }, [])
  useEffect(() => { kickHand() }, [loc.pathname, loc.search])
  useEffect(() => { hud.setOpener(openTask); return () => hud.setOpener(null) }, [openTask])

  // what is waiting, in the order Home shows it
  const ordered = useMemo(() => {
    const live = (data?.needs_you ?? []).flatMap((i) => (i.type === 'proposal' && !hidden.has(i.proposal.id) ? [i.proposal] : []))
    return [...live.filter((p) => p.kind !== 'scope'), ...live.filter((p) => p.kind === 'scope')]
  }, [data, hidden])
  const visible = ordered.map((p) => p.id)
  if (hand?.proposalId && !visible.includes(hand.proposalId)) visible.unshift(hand.proposalId)

  const voice = useVoice({
    visible,
    focus: hand?.proposalId ?? undefined,
    toast,
    hand,
    review: (id) => ordered.some((p) => p.id === id && p.verb === 'Review'),
    onMatch: voiceMatched,
  })
  useLayoutEffect(() => { publishVoice(voice) })
  useEffect(() => () => publishVoice(null), [])

  // At rest, something being read (a task open, a session, a file) is a small way to talk about
  // it. A card pressed on the page needs no announcing: what is said still applies to it.
  const reading = hand && (hand.kind === 'task' || hand.kind === 'session' || hand.kind === 'file')
  const restKey = reading && voice.supported ? `${hand.kind}|${hand.id}|${hand.name}|${hand.mark}` : ''
  useEffect(() => {
    hud.rest(hand && restKey ? { kind: hand.kind, id: hand.id, name: hand.name, mark: hand.mark } : null)
  }, [restKey]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => hud.rest(null), [])

  // Work just given: its honest state while it runs; when it lands, one press opens it.
  useEffect(() => {
    if (!watched || !data) return
    const { task, at } = watched
    const running = data.in_flight.find((t) => t.id === task.id)
    const done = data.done_today.find((d) => d.task.id === task.id)
    const base = { id: task.id, ref: task.ref, title: task.title, project: task.project }
    if (done) {
      hud.work({ ...base, status: 'done', phase: 'landed' })
      watched = null
      window.setTimeout(() => hud.work(null), LANDED_MS)
    } else if (running) {
      hud.work({ ...base, status: running.status, phase: Date.now() - at < TAKEN_MS ? 'taken' : 'running' })
    } else if (Date.now() - at > TAKEN_MS * 4) { watched = null; hud.work(null) }
  }, [data])

  // Open a waiting thing where it sits; a row on the page, else its task, else Home.
  const openRow = useCallback((sel: string, task?: string | null) => {
    const show = () => {
      const el = document.querySelector<HTMLElement>(sel)
      if (!el) return false
      el.scrollIntoView({ block: 'center', behavior: 'smooth' })
      el.querySelector<HTMLElement>(':scope > .k-row-head > [data-testid="row-title"][aria-expanded="false"]')?.click()
      return true
    }
    if (show()) return
    if (task) openTask(task)
    else { nav('/'); window.setTimeout(show, 400) }
  }, [nav, openTask])
  const openProposal = useCallback((p: Proposal) => openRow(`[data-proposal-id="${CSS.escape(p.id)}"]`, p.task?.id), [openRow])

  // The one thing that matters most: nothing runs without a model; then the first thing waiting.
  const first = ordered[0]
  useEffect(() => {
    if (noModel) hud.top({ id: 'model', kind: 'model', title: 'Connect a model', open: () => openRow('[data-testid="home-model"]') })
    else if (first) hud.top({ id: first.id, kind: first.kind, title: first.title, open: () => openProposal(first) })
    else hud.top(null)
  }, [noModel, first, openRow, openProposal])
  useEffect(() => () => hud.top(null), [])

  // After a decision, the next one waiting in the same project, offered once.
  const before = useRef<{ hidden: Set<string>; ordered: Proposal[] }>({ hidden, ordered })
  useEffect(() => {
    const was = before.current
    before.current = { hidden, ordered }
    const decided = [...hidden].filter((id) => !was.hidden.has(id))
    if (!decided.length) return
    const p = was.ordered.find((x) => x.id === decided[decided.length - 1])
    if (!p?.project) return
    const next = ordered.find((x) => x.project?.id === p.project?.id && !decided.includes(x.id))
    if (!next) return
    hud.next({ id: next.id, kind: next.kind, title: next.title, open: () => openProposal(next) })
  }, [hidden, ordered, openProposal])

  return <Dictation voice={voice} onSend={(t) => giveWork(t, voice.about)} />
}

// Proposal resolution with optimistic hiding shared across every view.
import { useSyncExternalStore } from 'react'
import { api, type Resolution } from '../api/client'
import type { Proposal } from '../api/types'
import { refresh } from './poll'

let hidden = new Set<string>()
const subs = new Set<() => void>()
const emit = () => subs.forEach((s) => s())

export function hide(id: string) { hidden = new Set(hidden).add(id); emit() }
export function unhide(id: string) { const n = new Set(hidden); n.delete(id); hidden = n; emit() }
export function useHidden() {
  return useSyncExternalStore((cb) => { subs.add(cb); return () => { subs.delete(cb) } }, () => hidden)
}

export function refreshAll() {
  refresh('home')
  refresh('projects')
  refresh(/^project:/)
  refresh(/^task:/)
  refresh(/^lens:/)
  refresh('priors')
  refresh('delegate-preview')
  refresh('reviewer')
}

type Toaster = { show: (m: string) => void; error: (e: unknown) => void }

export async function resolveProposal(p: Proposal, body: Resolution, toast: Toaster) {
  hide(p.id)
  try {
    const r = await api.resolve(p.id, body)
    const n = r?.effects?.tasks?.length ?? 0
    const review = p.verb === 'Review'
    const what = body.decision === 'reject' ? (review ? (body.note ? `Sent back: “${body.note}”` : 'Sent back') : 'Dismissed')
      : body.decision === 'answer' ? `Answered ${body.answer ?? ''}`.trim() : 'Accepted'
    toast.show(n ? `${what} · ${n} task${n === 1 ? '' : 's'} queued` : what)
    refreshAll()
    return r
  } catch (e) {
    unhide(p.id)
    toast.error(e)
    refreshAll()
    return null
  }
}

export async function routeProposal(p: Proposal, destination: string, toast: Toaster) {
  try {
    await api.route(p.id, destination)
  } catch (e) {
    toast.error(e)
  } finally {
    refresh('home')
    refresh(/^project:/)
  }
}

export const destLabel = (p: Proposal, value: string | null) =>
  p.destinations.find((d) => d.value === value)?.label ??
  (!value ? 'Choose' : value.startsWith('project:') ? (value.slice(8) === p.project?.id ? (p.project?.name ?? 'This project') : 'Other project') : value.replace(/_/g, ' '))

// ── delegate ────────────────────────────────────────────────
// Reviews the delegate may take. It never takes questions, blockers, learned facts,
// or anything that sends, spends, deletes or publishes — those stay with a person.
export const STAYS_WITH_YOU = 'questions, blockers, learned facts, anything that sends/spends/deletes/publishes'

type Toaster2 = Toaster & { show: (m: string, o?: { action?: { label: string; run: () => void } }) => void }

/** Features the backend may not have yet: probed once, remembered for the session. */
const missing = new Set<string>()
export const isMissing = (f: 'delegate' | 'reopen' | 'reviewer') => missing.has(f)
export const markMissing = (f: 'delegate' | 'reopen' | 'reviewer') => { if (missing.has(f)) return; missing.add(f); hidden = new Set(hidden); emit() }
export const useFeatures = () => { useHidden(); return { delegate: !missing.has('delegate'), reopen: !missing.has('reopen'), reviewer: !missing.has('reviewer') } }

export async function reopenProposal(id: string, toast: Toaster) {
  try {
    await api.reopen(id)
    unhide(id)
    toast.show('Back in Needs you')
  } catch (e) {
    if ((e as { status?: number }).status === 404 || (e as { status?: number }).status === 405) markMissing('reopen')
    toast.error(e)
  } finally {
    refreshAll()
  }
}

/** task id → the proposal the delegate resolved for it (so a receipt can offer undo). */
export const delegatedByTask = new Map<string, string>()

/** Hand proposals to the delegate (all eligible when ids is omitted). Optimistic: hidden first, restored if left. */
export async function delegateProposals(ids: string[] | undefined, toast: Toaster2) {
  ids?.forEach(hide)
  try {
    const r = await api.delegate(ids)
    r.resolved.forEach((x) => hide(x.proposal_id))
    r.left.forEach((x) => unhide(x.proposal_id))
    const n = r.resolved.length
    if (ids?.length === 1 && r.left.length) toast.show(`Stays with you · ${r.left[0].reason}`)
    else if (n) {
      const only = n === 1 ? r.resolved[0] : null
      toast.show(
        only ? `Delegated · ${only.decision === 'accept' ? 'accepted' : 'dismissed'} · ${only.reason}` : `Delegated ${n}${r.left.length ? ` · ${r.left.length} stay with you` : ''}`,
        only && !missing.has('reopen') ? { action: { label: 'Undo', run: () => void reopenProposal(only.proposal_id, toast) } } : undefined,
      )
    } else toast.show('Nothing the delegate can take')
    return r
  } catch (e) {
    ids?.forEach(unhide)
    if ((e as { status?: number }).status === 404) markMissing('delegate')
    toast.error(e)
    return null
  } finally {
    refreshAll()
  }
}

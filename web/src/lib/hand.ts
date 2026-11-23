// What is at hand: the one thing the person is on right now, so that what they say (and what
// the overlay offers) applies to it without naming it. One small store, read from the page
// itself as it changes, so no page has to report to it:
//   the session being read      (the session reader is open)
//   the item last pressed or moved to with the keyboard (a card or kit row, a task row, a file row)
//   the project the page is      (/p/…)
// Nothing at hand: words are new work.
import { useSyncExternalStore } from 'react'

export type Hand = {
  kind: 'proposal' | 'task' | 'file' | 'session' | 'project'
  id: string
  /** short: what it is called where it sits */
  name: string
  /** a proposal's kind (its mark), when the thing is or holds one */
  mark: string | null
  /** the decision it is or holds, if one is waiting: what spoken acts apply to */
  proposalId: string | null
}

let hand: Hand | null = null
const subs = new Set<() => void>()
const subscribe = (f: () => void) => { subs.add(f); return () => { subs.delete(f) } }
export const useHand = () => useSyncExternalStore(subscribe, () => hand)
export const handNow = () => hand

const ITEM = '[data-proposal-id], [data-task-id], [data-file]'
let last: Element | null = null
const text = (el: Element | null | undefined) => (el?.textContent ?? '').replace(/\s+/g, ' ').trim()
const kindOf = (el: Element) => (el.getAttribute('data-testid') ?? '').replace(/^proposal-/, '') || null

function itemHand(el: Element): Hand | null {
  const pid = el.getAttribute('data-proposal-id')
  if (pid) {
    const name = text(el.querySelector('.k-row-t > span:first-child'))
    return { kind: 'proposal', id: pid, name, mark: kindOf(el), proposalId: pid }
  }
  const file = el.getAttribute('data-file')
  if (file) return { kind: 'file', id: file, name: text(el.querySelector('[data-testid="file-open"]')) || 'File', mark: null, proposalId: null }
  const tid = el.getAttribute('data-task-id')
  if (tid) return { kind: 'task', id: tid, name: text(el.querySelector('.k-row-t > span:first-child')), mark: null, proposalId: null }
  return null
}

function read(): Hand | null {
  const session = document.querySelector('[data-testid="session-read"]')
  if (session) return { kind: 'session', id: 'session', name: session.getAttribute('aria-label') || 'Session', mark: null, proposalId: null }
  const el = (last?.isConnected ? last : null) ?? document.querySelector('.keynav [data-proposal-id].focused, .keynav [data-proposal-id][data-focus]')
  const item = el ? itemHand(el) : null
  if (item) return item
  const m = window.location.pathname.match(/^\/p\/([^/]+)/)
  if (m) return { kind: 'project', id: m[1], name: text(document.querySelector('[data-testid="project-name"]')) || 'Project', mark: null, proposalId: null }
  return null
}

let raf = 0
/** Look again (the page changed, the place changed, the person pressed or moved). */
export function kickHand() {
  if (raf || typeof window === 'undefined') return
  raf = window.requestAnimationFrame(() => {
    raf = 0
    const next = read()
    if (JSON.stringify(next) === JSON.stringify(hand)) return
    hand = next
    subs.forEach((f) => f())
  })
}

let started = false
/** Start following the person (once, for the whole app). */
export function followHand() {
  if (started || typeof document === 'undefined') return
  started = true
  // the item pressed is in hand; a press on nothing in particular lets go (the overlay itself never changes it)
  document.addEventListener('pointerdown', (e) => {
    const t = e.target as Element | null
    if (t?.closest?.('[data-testid="hud"]')) return
    last = t?.closest?.(ITEM) ?? (t?.closest?.('[data-testid="session-read"]') ? last : null)
    kickHand()
  }, true)
  document.addEventListener('focusin', (e) => {
    const t = e.target as Element | null
    if (t?.closest?.('[data-testid="hud"]')) return
    const it = t?.closest?.(ITEM)
    if (it) last = it
    kickHand()
  }, true)
  document.addEventListener('keyup', kickHand, true)
  new MutationObserver(kickHand).observe(document.body, { childList: true, subtree: true })
  kickHand()
}

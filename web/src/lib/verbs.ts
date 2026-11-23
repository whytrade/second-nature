// The verbs a thing already has on screen, gathered for its context menu
// (components/ContextMenu.tsx). Nothing here is new: each is what the thing's own view does.
import { api } from '../api/client'
import { refreshAll } from './actions'
import { menuToast, type MenuEntry } from '../components/ContextMenu'

type TaskLike = {
  id: string; ref: string; status: string; stale?: boolean; urgent?: boolean; day?: string | null; title?: string
  waiting_on?: string | null; latest_checkpoint?: { kind: string; summary: string } | null
}

/** A line the system writes about a task (how it arrived, that it was made, moved or
 *  decided), not one the work itself says. */
export const systemLine = (s: string) =>
  /^(Received via|Created|Cancelled|Plan applied|Plan revised|Answer added|Answer kept|Answered: |Interrupted|Done from your files|Read |Result: |Done: |Project .+ created|Used: |For |Back here from|Later: |Back: |Reviewer |Accepted|Rejected|Auto-approved |Retry requested|Started |Unblocked)/.test(s)
  || /^\S+ raised (risk|blocker|question|insight|fact|scope|plan|change)\b/.test(s)

/** What a live task says beyond its row, as one plain line, or nothing: why it stopped,
 *  what it waits on, or how far it has got in its own words. How it arrived, a tool's name
 *  and the money it spent are not it. */
export function taskLine(t: TaskLike): string | null {
  const c = t.latest_checkpoint
  if (!c?.summary || t.status === 'done' || t.status === 'cancelled') return null
  if (c.kind === 'failed') return t.status === 'failed' ? c.summary.replace(/^Stopped: /, '') : null
  if (c.kind === 'blocked') return t.status === 'waiting' ? c.summary : null
  if ((c.kind === 'note' || c.kind === 'progress') && !systemLine(c.summary)) return c.summary
  return null
}

/** Whether a task's row opens: a finished one to its result; a live one only when it has a
 *  line of its own or a way past being stuck (Retry). Otherwise its row already says it all,
 *  and its day and Cancel are in its menu. */
export function taskOpens(t: TaskLike): boolean {
  if (t.status === 'cancelled') return false
  if (t.status === 'done') return true
  return t.status === 'failed' || !!t.stale || !!taskLine(t)
}

const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`

/** A task's row: open it where it sits (close it when it is the open one), and its view's
 *  own Retry and Cancel (kit/sheets.tsx TaskSheet), on the same terms as there. While it is
 *  live, a person can say it comes first (Urgent) or no longer does, and the day it is for
 *  (backend/engine/order.py). */
export function taskVerbs(t: TaskLike, open: () => void): MenuEntry[] {
  const isOpen = new URLSearchParams(window.location.search).get('task') === t.id
  const terminal = t.status === 'done' || t.status === 'cancelled'
  const run = async (what: 'cancel' | 'retry') => {
    try {
      await (what === 'cancel' ? api.cancelTask(t.id) : api.retryTask(t.id))
      menuToast.show(what === 'cancel' ? `Cancelled ${t.ref}` : `Retry queued for ${t.ref}`)
    } catch (e) { menuToast.error(e) } finally { refreshAll() }
  }
  const urgent = async () => {
    try { await api.setUrgent(t.id, !t.urgent) } catch (e) { menuToast.error(e) } finally { refreshAll() }
  }
  const today = new Date()
  const tomorrow = new Date(today.getFullYear(), today.getMonth(), today.getDate() + 1)
  const on = (day: string | null) => async () => {
    try { await api.patchTask(t.id, day ? { day } : { clear_day: true }) } catch (e) { menuToast.error(e) } finally { refreshAll() }
  }
  const day = (label: string, d: Date) => ({ label, checked: t.day === iso(d), run: on(t.day === iso(d) ? null : iso(d)), testid: `menu-day-${label.toLowerCase()}` })
  return [
    taskOpens(t) && { label: isOpen ? 'Close' : 'Open', run: open, testid: 'menu-open' },
    (t.status === 'failed' || t.status === 'cancelled' || t.stale) && { label: 'Retry', run: () => void run('retry'), testid: 'menu-retry' },
    !terminal && { label: t.urgent ? 'Not urgent' : 'Urgent', run: () => void urgent(), testid: 'menu-urgent' },
    !terminal && 'sep',
    !terminal && day('Today', today),
    !terminal && day('Tomorrow', tomorrow),
    !terminal && !!t.day && t.day !== iso(today) && t.day !== iso(tomorrow) && { label: 'No day', run: on(null), testid: 'menu-day-none' },
    !terminal && 'sep',
    !terminal && { label: 'Cancel', danger: true, run: () => void run('cancel'), testid: 'menu-cancel' },
  ]
}

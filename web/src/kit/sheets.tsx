// What an opened decision or task shows, the same wherever it is listed (Home, a project's
// page): the thing itself (kit/forms), anything it asks, and its one or two verbs. Where a
// project keeps its decisions, a question also takes votes and a proposal shows what it
// learned from (Why this?), each confirmed or forgotten there.
import { useEffect, useState, type RefObject } from 'react'
import { api } from '../api/client'
import type { PriorChip, Proposal, TaskDetail, TaskRow } from '../api/types'
import { refreshAll, routeProposal } from '../lib/actions'
import { copyText } from '../lib/clipboard'
import { fmtValue } from '../lib/format'
import { useSession } from '../lib/session'
import { useToast } from '../lib/toast'
import { systemLine, taskLine, taskOpens } from '../lib/verbs'
import type { Verb } from './Button'
import { Field } from './Field'
import type { State } from './Mark'
import { Pick } from './Pick'
import { Row } from './Row'
import { Sheet, type Detail } from './Sheet'
import { Result, type FileRef, type Form } from './forms/Result'
import type { PlanForm } from './forms/Plan'

/** A task's status as a Row's state. */
export const STATE: Record<TaskRow['status'], State> = { queued: 'idle', running: 'running', waiting: 'waiting', done: 'done', failed: 'failed', cancelled: 'idle' }
/** Only what warns gets a mark. */
export const WARN: Partial<Record<Proposal['kind'], [string, 'red' | 'amber']>> = { blocker: ['blocker', 'red'], risk: ['warning', 'amber'] }

const details = new Map<string, TaskDetail>()
/** A task's files and decisions, fetched when its row opens (no clock). */
function useDetail(taskId: string | null | undefined, open: boolean) {
  const [d, setD] = useState<TaskDetail | undefined>(() => (taskId ? details.get(taskId) : undefined))
  useEffect(() => {
    if (!taskId || !open) return
    let live = true
    api.task(taskId).then((t) => { details.set(taskId, t); if (live) setD(t) }).catch(() => {})
    return () => { live = false }
  }, [taskId, open])
  return d
}

const made = (d: TaskDetail | undefined): FileRef[] => (d?.artifacts ?? []).filter((a) => a.kind === 'file' && a.url)
export const formOf = (p: Pick<Proposal, 'payload'> | undefined): Form | null => {
  const f = (p?.payload as { form?: Form } | null)?.form
  return f && typeof f === 'object' && 'kind' in f ? f : null
}
/** A gated tool's call that looks like a message: shown as the message, and its verb is Send. */
export function messageOf(p: Proposal): Form | null {
  const a = (p.payload as { tool?: string; args?: Record<string, unknown> } | null)?.args
  if (!(p.payload as { tool?: string })?.tool || !a) return null
  const to = a.to ?? a.recipient ?? a.recipients
  const body = a.body ?? a.text ?? a.message
  if (!to || typeof body !== 'string') return null
  return { kind: 'email', to: (Array.isArray(to) ? to : [to]).map(String), subject: String(a.subject ?? ''), body }
}
const from = (p: Proposal) => {
  const used = typeof p.payload?.used === 'string' ? (p.payload.used as string) : ''
  return used.startsWith('From ') ? used.slice(5) : ''
}
/** A written email (not a gated tool's message). Nothing here sends mail, so its one verb is
 *  Copy: the words go to the clipboard, to paste into the person's own mail, and it is taken. */
export const emailOf = (p: Pick<Proposal, 'payload'> | undefined) => { const f = formOf(p); return f?.kind === 'email' ? f : null }
/** The row's one verb: Send for a message a tool will send, Copy for a written email, else its own. */
export const verbOf = (p: Proposal) => (messageOf(p) ? 'Send' : p.verb === 'Review' ? (emailOf(p) ? 'Copy' : 'Accept') : p.verb)
const words = (p: Proposal) => (p.payload as { finding?: string } | null)?.finding || p.body

export type Decide = (d: 'accept' | 'reject' | 'answer', extra?: { answer?: string; note?: string; destination?: string; final_payload?: unknown }) => void

/** A decision waiting, opened. `kept`: where its project keeps it (votes, Why this?). */
export function ProposalSheet({ p, onDecide, noteRef, kept }: { p: Proposal; onDecide: Decide; noteRef: RefObject<HTMLInputElement | null>; kept?: boolean }) {
  const [note, setNote] = useState('')
  const [own, setOwn] = useState('')
  const [dest, setDest] = useState<string | null>(p.destination)
  const toast = useToast()
  const { me } = useSession()
  const review = p.verb === 'Review'
  const detail = useDetail(p.task?.id, review || p.kind === 'change')
  const message = messageOf(p)
  const base = p.kind === 'plan' ? ((p.final_payload ?? p.payload) as PlanForm) : null
  const [draft, setDraft] = useState<PlanForm | null>(null)
  const files = review ? made(detail) : []
  const show = (
    <>
      <Result plan={draft ?? base} planBase={base ?? undefined} onPlan={base ? setDraft : undefined} form={message ?? formOf(p)} files={files} text={base ? null : words(p)} />
      {!!p.steps?.length && <Steps steps={p.steps} />}
      {kept && !!p.priors_used?.length && <Why priors={p.priors_used} />}
    </>
  )
  const facts = [
    from(p) && { label: 'From', value: from(p), testid: 'result-used' },
    p.kind === 'insight' && p.source?.label && !from(p) && { label: 'Source', value: p.source.label },
    ...(Array.isArray(p.payload?.problems) ? (p.payload.problems as string[]) : []).map((x) => ({ label: 'Check', value: x })),
    !!p.changed_since?.length && { label: 'Changed', value: p.changed_since.join(', ') },
  ].filter(Boolean) as { label: string; value: string; testid?: string }[]

  if (p.kind === 'question') {
    const options = (p.options ?? []).map((o) => ({ value: o.key, label: o.label }))
    // a vote is a leaning, not a decision: who leans which way, and the person's own
    const votes: Detail[] = kept
      ? options.map((o) => ({ label: o.label, value: p.votes.filter((v) => v.option === o.value).map((v) => v.name).join(', '), testid: `votes-${o.value}` })).filter((d) => d.value)
      : []
    const mine = p.votes.find((v) => v.name === me?.user.name)?.option ?? null
    const vote = (key: string) => { api.vote(p.id, key).then(() => toast.show('Vote added'), toast.error).finally(refreshAll) }
    return (
      <Sheet show={p.body ? <p className="k-answer">{p.body}</p> : null} details={votes}>
        <Pick label={kept ? 'Answer' : undefined} testid="option" options={options} value={p.leaning} onChange={(v) => onDecide('answer', { answer: v })} />
        {kept && <Pick label="Vote" testid="vote" options={options} value={mine} onChange={vote} />}
        <Field value={own} onChange={setOwn} placeholder="Your own answer" testid="option-add-input" onEnter={() => own.trim() && onDecide('answer', { answer: own.trim() })} />
      </Sheet>
    )
  }
  const edited = !!draft && JSON.stringify(draft) !== JSON.stringify(base)
  const verb: Verb = {
    label: verbOf(p), testid: 'verb',
    run: () => onDecide('accept', { ...(dest ? { destination: dest } : {}), ...(edited ? { final_payload: draft } : {}) }),
  }
  if (review) {
    const back: Verb = { label: 'Send back', run: () => onDecide('reject', { note: note.trim() }), testid: 'send-back' }
    return (
      <Sheet show={show} details={facts} verbs={note.trim() ? [back, verb] : [verb]}>
        <Field value={note} onChange={setNote} placeholder="What to change" describe="What to change before it comes back"
          testid="send-back-note" inputRef={noteRef} onEnter={() => note.trim() && back.run()} />
      </Sheet>
    )
  }
  return (
    <Sheet show={show} details={facts} verbs={[verb, { label: 'Dismiss', run: () => onDecide('reject'), testid: 'reject' }]}>
      {p.kind === 'scope' && p.destinations.length > 0 && (
        <Pick testid="destination" options={p.destinations} value={dest}
          onChange={(v) => { setDest(v); void routeProposal(p, v, toast) }} />
      )}
    </Sheet>
  )
}

function Steps({ steps }: { steps: NonNullable<Proposal['steps']> }) {
  const [open, setOpen] = useState(false)
  return (
    <Row testid="steps-toggle" mark={null} title={`${steps.length} steps before it`} open={open} onOpen={() => setOpen((o) => !o)}>
      <Sheet show={<div>{steps.map((st) => <Row key={st.task_id} testid="step" title={st.title} facts={[<span data-testid="step-result">{st.result.replace(/\s+/g, ' ').slice(0, 160)}</span>]} />)}</div>} />
    </Row>
  )
}

const TRUST: Record<PriorChip['trust'], string | null> = { derived: null, confirmed: 'confirmed', contested: 'contested', stale: 'stale' }

/** What it learned that shaped this, each one confirmed or forgotten in place. */
function Why({ priors }: { priors: PriorChip[] }) {
  const toast = useToast()
  const [open, setOpen] = useState(false)
  const [at, setAt] = useState<string | null>(null)
  const [now, setNow] = useState<Record<string, 'confirmed' | 'forgotten'>>({})
  const press = (c: PriorChip, what: 'confirmed' | 'forgotten') => {
    setNow((s) => ({ ...s, [c.field_id]: what }))
    setAt(null)
    ;(what === 'confirmed' ? api.confirmPrior(c.field_id) : api.forgetPrior(c.field_id))
      .then(() => { toast.show(`${what === 'confirmed' ? 'Confirmed' : 'Forgot'}: ${c.label}`); refreshAll() })
      .catch((e) => { setNow((s) => { const n = { ...s }; delete n[c.field_id]; return n }); toast.error(e) })
  }
  const shown = priors.filter((c) => now[c.field_id] !== 'forgotten')
  return (
    <Row testid="why-this" mark={null} title="Why this?" facts={[String(shown.length)]} open={open} onOpen={() => setOpen((o) => !o)}>
      <Sheet show={(
        <div data-testid="why-list">
          {shown.map((c) => {
            const trust = now[c.field_id] === 'confirmed' ? 'confirmed' : c.trust
            const confirm: Verb | undefined = trust === 'confirmed' ? undefined : { label: 'Confirm', testid: 'prior-chip-confirm', run: () => press(c, 'confirmed') }
            const forget: Verb = { label: 'Forget', testid: 'prior-chip-forget', run: () => press(c, 'forgotten') }
            return (
              <Row key={c.field_id} testid="prior" title={c.label} facts={[fmtValue(c.value), TRUST[trust]]} verb={confirm}
                open={at === c.field_id} onOpen={() => setAt((x) => (x === c.field_id ? null : c.field_id))}>
                <Sheet verbs={confirm ? [confirm, forget] : [forget]} />
              </Row>
            )
          })}
        </div>
      )} />
    </Row>
  )
}

type TaskT = Parameters<typeof taskOpens>[0] & { day?: string | null }

/** A task, opened: a finished one shows what it made or said (as itself); a live one the one
 *  line it has of its own (why it stopped, what it waits on), its day (a person sets it; it
 *  places the task, backend/engine/order.py) and its one verb. A live task with none of that
 *  does not open (`TaskSheet.opens`): its row says it all, and its day and Cancel are in its menu. */
export function TaskSheet({ t, done, summary, details }: { t: TaskT; done?: boolean; summary?: string | null; details?: (Detail | false | undefined)[] }) {
  const d = useDetail(t.id, true)
  const toast = useToast()
  const [day, setDay] = useState(t.day ?? '')
  useEffect(() => { setDay(t.day ?? '') }, [t.day])
  const setOn = (v: string) => {
    setDay(v)
    api.patchTask(t.id, v ? { day: v } : { clear_day: true }).catch((e) => { setDay(t.day ?? ''); toast.error(e) }).finally(refreshAll)
  }
  const shown = (details ?? []).filter((x): x is Detail => !!x)
  if (done) {
    const accepted = d?.proposals.find((p) => p.status === 'accepted' && (formOf(p) || p.verb === 'Review'))
    // a taken email can still be copied: it is the one thing to do with it
    const mail = emailOf(accepted)
    const copy = mail && { label: 'Copy', testid: 'copy', run: () => toast.show(copyText(mail.body) ? 'Copied' : 'Copy did not work here') }
    return (
      <Sheet show={<Result form={formOf(accepted)} files={made(d)} text={accepted?.body || own(summary, t.title)} />}
        details={shown} verbs={copy ? [copy] : []} />
    )
  }
  const retry = t.status === 'failed' || t.stale
  const verb: Verb = {
    label: retry ? 'Retry' : 'Cancel', quiet: !retry, testid: retry ? 'task-retry' : 'task-cancel',
    run: () => {
      (retry ? api.retryTask(t.id) : api.cancelTask(t.id))
        .then(() => toast.show(retry ? `Retry queued for ${t.ref}` : `Cancelled ${t.ref}`), toast.error).finally(refreshAll)
    },
  }
  return (
    <Sheet text={taskLine(t)} details={shown} verbs={[verb]}>
      <Field label="Day" type="date" value={day} onChange={setOn} testid="task-day" />
    </Sheet>
  )
}
TaskSheet.opens = (p: { t: TaskT; done?: boolean }) => (p.done ? p.t.status !== 'cancelled' : taskOpens(p.t))

/** A finished task's own words, not a line about it: how it arrived, that it was made, or
 *  its title again say nothing the row does not. */
const own = (s?: string | null, title?: string) => (!s || s === title || (systemLine(s) && !s.startsWith('Answered: ')) ? null : s)

/** A decision already made and kept (an answer, a known risk, an insight): shown as itself. */
export function KeptSheet({ p }: { p: Proposal }) {
  const d = useDetail(p.task?.id, p.verb === 'Review')
  const answer = p.kind === 'question' && p.answer ? (p.options?.find((o) => o.key === p.answer)?.label ?? p.answer) : null
  const facts: Detail[] = []
  if (answer) facts.push({ label: 'Answer', value: answer })
  if (p.source?.label) facts.push({ label: 'Source', value: p.source.label })
  return <Sheet show={<Result form={formOf(p)} files={p.verb === 'Review' ? made(d) : []} text={words(p)} />} details={facts} />
}

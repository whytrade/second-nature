// A project, from the kit (web/src/kit): a line for new work in it, what in it needs you, the
// work still open, the work finished (one line until asked for), what was decided and kept,
// and its story. A row opens in place with the same sheets as Home (kit/sheets); nothing
// slides in from the side.
import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ArrowUp } from 'lucide-react'
import { api } from '../api/client'
import type { ProjectDetail, Proposal, TaskRow } from '../api/types'
import { refreshAll, resolveProposal, useHidden } from '../lib/actions'
import { copyText } from '../lib/clipboard'
import { ago, placedBy } from '../lib/format'
import { useHotkeys } from '../lib/hotkeys'
import { useOpenTask } from '../lib/nav'
import { usePoll } from '../lib/poll'
import { useSession } from '../lib/session'
import { useToast } from '../lib/toast'
import { taskVerbs } from '../lib/verbs'
import { menuOn } from '../components/ContextMenu'
import { Button, Field, Page, Row, Section } from '../kit'
import { KeptSheet, ProposalSheet, STATE, TaskSheet, WARN, emailOf, verbOf, type Decide } from '../kit/sheets'

// Attention does not grow with the number of things: past a few, the rest is one row.
const CAP = 5
const live = (t: TaskRow) => t.status !== 'done' && t.status !== 'cancelled'
/** Beats the rows already say; they show when the whole story is asked for. */
const MINOR = new Set(['started', 'review_requested', 'accepted', 'finished', 'plan_proposed', 'progress'])

export default function ProjectPage() {
  const { id = '' } = useParams()
  return <Project key={id} id={id} />
}

function Project({ id }: { id: string }) {
  const { data, error } = usePoll<ProjectDetail>(`project:${id}`, () => api.project(id))
  const hidden = useHidden()
  const toast = useToast()
  const { me } = useSession()
  const openTask = useOpenTask()
  const noteRef = useRef<HTMLInputElement>(null)
  const [openSet, setOpen] = useState<string | null | undefined>(undefined)
  const [all, setAll] = useState<Record<string, boolean>>({})
  useHotkeys({ Escape: () => setOpen(null) })

  // both lists come placed by the server's one rule (backend/engine/order.py)
  const needs = useMemo(() => (data?.needs_you ?? []).filter((p) => !hidden.has(p.id)), [data, hidden])
  const kept = useMemo(() => (data ? [...data.questions, ...data.risks, ...data.insights] : [])
    .filter((p) => p.status !== 'pending')
    .sort((a, b) => (b.decided_at ?? b.created_at).localeCompare(a.decided_at ?? a.created_at)), [data])
  const tasks = useMemo(() => (data ? [...data.milestones.flatMap((m) => m.tasks), ...data.unsorted] : []), [data])
  // a task whose result waits for review is that result, already under Needs you
  const inFlight = useMemo(() => {
    const reviewed = new Set(needs.filter((p) => p.verb === 'Review' && p.task).map((p) => p.task!.id))
    return (data?.in_flight ?? []).filter((t) => !reviewed.has(t.id))
  }, [data, needs])
  const finished = useMemo(() => tasks.filter((t) => !live(t)).sort((a, b) => (b.done_at ?? b.created_at).localeCompare(a.done_at ?? a.created_at)), [tasks])
  const story = useMemo(() => (data?.journal ?? []).filter((c) => c.kind !== 'spend' && !c.summary.startsWith('Received via')).sort((a, b) => b.created_at.localeCompare(a.created_at)), [data])
  const msName = new Map((data?.milestones ?? []).map((m) => [m.id, m.name]))

  // Until the person moves, the first result waiting is the one in hand, shown as itself.
  const firstResult = needs.slice(0, CAP).findIndex((p) => p.verb === 'Review')
  const open = openSet !== undefined ? openSet : firstResult >= 0 ? needs[firstResult].id : null
  const toggle = (k: string) => setOpen(open === k ? null : k)

  // A task asked for by address (?task=…, from the overlay, a link or the journal) opens where
  // it sits here; one from another project opens on that project's page.
  const [params, setParams] = useSearchParams()
  const nav = useNavigate()
  const wanted = params.get('task')
  useEffect(() => {
    if (!wanted || !data) return
    const clear = () => setParams((prev) => { const q = new URLSearchParams(prev); q.delete('task'); q.delete('artifact'); return q }, { replace: true })
    const n = needs.findIndex((p) => p.task?.id === wanted)
    const f = inFlight.findIndex((t) => t.id === wanted)
    const d = finished.findIndex((t) => t.id === wanted)
    if (n < 0 && f < 0 && d < 0) {
      api.task(wanted).then((t) => (t.task.project.id !== id ? nav(`/p/${t.task.project.id}?task=${wanted}`, { replace: true }) : clear())).catch(clear)
      return
    }
    setAll((a) => ({ ...a, ...(n >= CAP && { needs: true }), ...(f >= CAP && { flight: true }), ...(d >= 0 && { done: true }), ...(d >= CAP && { doneAll: true }) }))
    setOpen(n >= 0 ? needs[n].id : `t:${wanted}`)
    clear()
    window.setTimeout(() => document.querySelector(`[data-task-id="${wanted}"], [data-task-host="${wanted}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }), 80)
  }, [wanted, data, needs, inFlight, finished, id, nav, setParams])

  const decide = (p: Proposal, decision: Parameters<Decide>[0], extra: Parameters<Decide>[1] = {}) => {
    if (open === p.id) setOpen(undefined) // the next result waiting is shown in its place
    const body: Parameters<typeof resolveProposal>[1] = { decision, ...extra }
    if (decision === 'reject' && !extra?.note) delete body.note
    // a written email's verb is Copy: its words go to the clipboard as it is taken
    const mail = decision === 'accept' && verbOf(p) === 'Copy' ? emailOf(p) : null
    const copied = mail ? copyText(mail.body) : false
    const said = mail ? { ...toast, show: (m: string) => toast.show(m !== 'Accepted' ? m : copied ? 'Copied' : 'Accepted · copy did not work here') } : toast
    void resolveProposal(p, body, said)
  }

  const proposalRow = (p: Proposal) => {
    const review = p.verb === 'Review'
    const label = verbOf(p)
    const [mark, tone] = WARN[p.kind] ?? [null, undefined]
    const primary = () => (p.kind === 'question' ? setOpen(p.id) : decide(p, 'accept'))
    const back = () => {
      if (!review) { decide(p, 'reject'); return }
      setOpen(p.id)
      window.setTimeout(() => noteRef.current?.focus(), 60)
    }
    return (
      <Row
        key={p.id} testid={`proposal-${p.kind}`} mark={mark} tone={tone} title={p.title}
        facts={[placedBy(p.task), p.waiting_on && `on ${p.waiting_on}`, ago(p.created_at)]}
        verb={{ label, testid: 'verb', run: primary }}
        open={open === p.id} onOpen={() => toggle(p.id)}
        attrs={{
          'data-proposal-id': p.id, 'data-task-host': p.task?.id,
          ...menuOn(() => [
            { label, run: primary, testid: 'menu-verb' },
            review ? { label: 'Send back', run: back } : { label: 'Dismiss', run: back, testid: 'menu-dismiss' },
          ]),
        }}
      >
        <ProposalSheet p={p} kept noteRef={noteRef} onDecide={(d, extra) => decide(p, d, extra)} />
      </Row>
    )
  }

  const taskRow = (t: TaskRow) => {
    const k = `t:${t.id}`
    const when = ago(t.done_at ?? t.latest_checkpoint?.created_at ?? t.created_at)
    const state = t.status === 'cancelled' ? 'cancelled'
      : t.waiting_on ? `on ${t.waiting_on === me?.user.name ? 'you' : t.waiting_on}`
        : t.stale ? `quiet ${when}` : when
    return (
      <Row
        key={t.id} testid="task-row" state={STATE[t.status]} mark={null} title={t.title}
        facts={[t.milestone_id ? msName.get(t.milestone_id) : null, placedBy(t), state]}
        open={open === k} onOpen={() => toggle(k)}
        attrs={{ 'data-task-id': t.id, ...menuOn(() => taskVerbs(t, () => toggle(k))) }}
      >
        <TaskSheet t={t} done={!live(t)} summary={t.latest_checkpoint?.summary} details={[!!t.agent && { label: 'Agent', value: t.agent.name, testid: 'agent-tag' }]} />
      </Row>
    )
  }

  const keptRow = (p: Proposal) => {
    const [mark, tone] = WARN[p.kind] ?? [null, undefined]
    const answer = p.kind === 'question' && p.answer ? (p.options?.find((o) => o.key === p.answer)?.label ?? p.answer) : null
    return (
      <Row
        key={p.id} testid={`kept-${p.kind}`} mark={mark} tone={tone} title={p.title}
        facts={[answer ?? p.category, ago(p.decided_at ?? p.created_at)]}
        open={open === `k:${p.id}`} onOpen={() => toggle(`k:${p.id}`)}
      >
        <KeptSheet p={p} />
      </Row>
    )
  }

  const capped = <T,>(key: string, xs: T[]) => (all[key] ? xs : xs.slice(0, CAP))
  const more = (key: string, n: number) => n > CAP && !all[key]
    ? <Row key="more" mark={null} title={`${n - CAP} more`} testid={`${key}-more`} onOpen={() => setAll((a) => ({ ...a, [key]: true }))} />
    : null
  const told = all.journal ? story : story.filter((c) => !MINOR.has(c.kind)).slice(0, CAP)

  return (
    <Page title={data && <span data-testid="project-name">{data.project.name}</span>} testid="project-page">
      {error && !data && <p className="k-empty">The project could not load.</p>}
      {data && <NewTask data={data} />}

      {needs.length > 0 && (
        <Section title="Needs you" mark="bell" tone="accent" testid="needs-you">
          {capped('needs', needs).map(proposalRow)}
          {more('needs', needs.length)}
        </Section>
      )}

      {inFlight.length > 0 && (
        <Section title="In progress" mark="clock" testid="in-flight">
          {capped('flight', inFlight).map(taskRow)}
          {more('flight', inFlight.length)}
        </Section>
      )}

      {finished.length > 0 && (
        <Section
          title="Done" mark="badge" tone="green" count={finished.length} testid="done"
          control={<Button testid="fold-completed" pressed={!!all.done} onClick={() => setAll((a) => ({ ...a, done: !a.done }))}>{all.done ? 'Hide' : 'Show'}</Button>}
        >
          {all.done && capped('doneAll', finished).map(taskRow)}
          {all.done && more('doneAll', finished.length)}
        </Section>
      )}

      {kept.length > 0 && (
        <Section title="Decided" mark="branch" testid="decided">
          {capped('kept', kept).map(keptRow)}
          {more('kept', kept.length)}
        </Section>
      )}

      {story.length > 0 && (
        <Section title="Journal" mark="book" testid="journal">
          {told.map((c) => (
            <Row
              key={c.id} testid="checkpoint" state={c.kind === 'failed' ? 'failed' : 'idle'} mark={null} title={c.summary}
              facts={[c.task_ref, ago(c.created_at)]} onOpen={c.task_id ? () => openTask(c.task_id!) : undefined}
            />
          ))}
          {!all.journal && story.length > told.length && (
            <Row key="more" mark={null} title={`${story.length - told.length} more`} testid="journal-more" onOpen={() => setAll((a) => ({ ...a, journal: true }))} />
          )}
        </Section>
      )}
    </Page>
  )
}

/** New work in this project, typed on its one line: it goes to the milestone still open. */
function NewTask({ data }: { data: ProjectDetail }) {
  const toast = useToast()
  const ms = data.milestones
  const milestone = (ms.find((m) => m.status === 'open' && m.progress.done < m.progress.total) ?? ms[ms.length - 1])?.id
  const [title, setTitle] = useState('')
  const [busy, setBusy] = useState(false)
  const add = async () => {
    const t = title.trim()
    if (!t || busy) return
    setBusy(true)
    try {
      const row = await api.createTask({ project_id: data.project.id, milestone_id: milestone, title: t, kind: 'chore' })
      toast.show(`Created ${row.ref}`)
      setTitle('')
      refreshAll()
    } catch (e) { toast.error(e) } finally { setBusy(false) }
  }
  return (
    <Field value={title} onChange={setTitle} onEnter={() => void add()} disabled={busy} placeholder="New task" testid="milestone-add-input"
      end={<>{title.trim() && <Button primary label="Create" testid="milestone-add-send" onClick={() => void add()} disabled={busy}><ArrowUp size={15} /></Button>}</>} />
  )
}

// Home, from the kit (web/src/kit): what needs you, what is in flight, what got done and
// what came out. A row opens in place; a result shows as the thing it is (kit/forms), with
// its one verb under it and a line for what to change. Nothing slides in from the side.
import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { ArrowUp } from 'lucide-react'
import { api } from '../api/client'
import type { DelegatePreview, DoneItem, Home as HomeT, Proposal, Result as ResultT, TaskRow } from '../api/types'
import { delegateProposals, delegatedByTask, isMissing, markMissing, refreshAll, reopenProposal, resolveProposal, useFeatures, useHidden } from '../lib/actions'
import { copyText } from '../lib/clipboard'
import { ago, clock, placedBy } from '../lib/format'
import { useHotkeys } from '../lib/hotkeys'
import { usePoll } from '../lib/poll'
import { useSession } from '../lib/session'
import { hud } from '../lib/hud'
import { useToast } from '../lib/toast'
import { taskVerbs } from '../lib/verbs'
import { onVoiceMatch, useSharedVoice, voiceLabel } from '../lib/voice'
import { giveWork } from '../components/Companion'
import { menuOn } from '../components/ContextMenu'
import { Glass } from '../components/glass/Glass'
import { Button, Field, Page, Row, Section, Sheet, type Verb } from '../kit'
import { Result } from '../kit/forms/Result'
import { ProposalSheet, STATE, TaskSheet, WARN, emailOf, verbOf } from '../kit/sheets'
import { Brought } from './intake/Brought'
import { useSmartDrop } from './intake/SmartDrop'
import { ModelRow, unset, useLlm } from './settings/Model'

type Needs = HomeT['needs_you'][number]
const keyOf = (i: Needs) => (i.type === 'stale' ? `stale:${i.task.id}` : i.proposal.id)
// Attention does not grow with the number of things waiting: the rest is one row.
const CAP = 5
const statusOf = (e: unknown) => (e as { status?: number } | null)?.status
const hours = (m: number) => (m >= 120 ? `${Math.round(m / 60)}h` : `${m}m`)

// ── Home ─────────────────────────────────────────────────────────────────────

export default function Home() {
  const { data, error } = usePoll<HomeT>('home', api.home)
  const hidden = useHidden()
  const features = useFeatures()
  const toast = useToast()
  const voice = useSharedVoice()
  const { me } = useSession()
  // Every row is one line until it is pressed; the first result waiting is only the one in focus.
  const [focusSet, setFocus] = useState<number | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [all, setAll] = useState<Record<string, boolean>>({})
  const [text, setText] = useState('')
  const [posting, setPosting] = useState(false)
  const [adding, setAdding] = useState(false)
  const [broughtShown, setBroughtShown] = useState(false)
  const newRef = useRef<HTMLInputElement>(null)
  const noteRef = useRef<HTMLInputElement>(null)
  // The keyboard cursor shows only while the keyboard is in use (and the bar follows it).
  const [keyNav, setKeyNav] = useState(false)
  useEffect(() => {
    const on = (e: KeyboardEvent) => { if (!e.metaKey && !e.ctrlKey && !e.altKey && !(e.target as HTMLElement | null)?.closest?.('input, textarea, select, [contenteditable]')) setKeyNav(true) }
    const off = () => setKeyNav(false)
    window.addEventListener('keydown', on); window.addEventListener('mousemove', off); window.addEventListener('pointerdown', off)
    return () => { window.removeEventListener('keydown', on); window.removeEventListener('mousemove', off); window.removeEventListener('pointerdown', off) }
  }, [])

  const needs = useMemo(() => (data?.needs_you ?? []).filter((i) => i.type === 'stale' || !hidden.has(i.proposal.id)), [data, hidden])
  const results = useMemo(() => (Array.isArray(data?.results) ? data!.results! : []), [data])
  const firstResult = needs.slice(0, CAP).findIndex((i) => i.type === 'proposal' && i.proposal.verb === 'Review')
  const f = Math.min(focusSet ?? Math.max(0, firstResult), Math.max(0, needs.length - 1))
  const shown = all.needs || f >= CAP ? needs : needs.slice(0, CAP)
  const cur = needs[f]
  const empty = !!data && !needs.length && !data.in_flight.length && !data.done_today.length && !data.decided_today?.length && !results.length && !data.later?.length
  // nothing connected: one row says so, with the one way to connect (Settings' own row)
  const owner = me?.user.role === 'owner'
  const llm = useLlm(owner)
  const noModel = owner && unset(llm)
  // the ways in open on an empty Home and stay while things are brought, or when Add is pressed
  useEffect(() => { if (empty && !broughtShown) setAdding(true) }, [empty, broughtShown])
  const drop = useSmartDrop({ place: 'home', open: adding, onOpen: () => setAdding(true) })

  // a remark that matched something folded away opens it (the voice lives in the overlay)
  const needsRef = useRef(needs)
  useEffect(() => { needsRef.current = needs })
  useEffect(() => onVoiceMatch((ids) => {
    const at = needsRef.current.findIndex((i) => i.type === 'proposal' && i.proposal.id === ids[0])
    if (at >= CAP) setAll((a) => ({ ...a, needs: true }))
    if (at >= 0) setFocus(at)
  }), [])

  // A task asked for by address (?task=…, from the overlay or a link) opens where it sits on
  // Home; one that is not here opens on its project's page. Nothing slides in from the side.
  const [params, setParams] = useSearchParams()
  const nav = useNavigate()
  const wanted = params.get('task')
  useEffect(() => {
    if (!wanted || !data) return
    const n = needs.findIndex((i) => (i.type === 'stale' ? i.task.id : i.proposal.task?.id) === wanted)
    const key = n >= 0 ? keyOf(needs[n])
      : data.in_flight.some((t) => t.id === wanted) ? wanted
        : data.done_today.some((d) => d.task.id === wanted) ? `d:${wanted}`
          : (() => { const r = results.find((x) => x.task?.id === wanted); return r ? `r:${r.id}` : null })()
    if (!key) {
      api.task(wanted).then((t) => nav(`/p/${t.task.project.id}?task=${wanted}`, { replace: true })).catch(() => {})
      return
    }
    if (n >= CAP) setAll((a) => ({ ...a, needs: true }))
    if (data.in_flight.findIndex((t) => t.id === wanted) >= CAP) setAll((a) => ({ ...a, flight: true }))
    if (n >= 0) setFocus(n)
    setOpen(key)
    setParams((prev) => { const q = new URLSearchParams(prev); q.delete('task'); q.delete('artifact'); return q }, { replace: true })
    window.setTimeout(() => document.querySelector(`[data-task-id="${wanted}"], [data-task-host="${wanted}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }), 80)
  }, [wanted, data, needs, results, nav, setParams])

  const decide = (p: Proposal, decision: 'accept' | 'reject' | 'answer', extra: { answer?: string; note?: string; destination?: string; final_payload?: unknown } = {}) => {
    if (open === p.id) setOpen(null)
    const body: Parameters<typeof resolveProposal>[1] = { decision, ...extra }
    if (decision === 'reject' && !extra.note) delete body.note
    // a written email's verb is Copy: its words go to the clipboard as it is taken
    const mail = decision === 'accept' && verbOf(p) === 'Copy' ? emailOf(p) : null
    const copied = mail ? copyText(mail.body) : false
    const said = mail ? { ...toast, show: (m: string) => toast.show(m !== 'Accepted' ? m : copied ? 'Copied' : 'Accepted · copy did not work here') } : toast
    void resolveProposal(p, body, said)
  }
  const primary = (i: Needs | undefined) => {
    if (!i) return
    if (i.type === 'stale') { setOpen(keyOf(i)); return }
    const p = i.proposal
    if (p.kind === 'question') {
      const key = p.leaning ?? p.options?.[0]?.key
      if (key) decide(p, 'answer', { answer: key })
      return
    }
    decide(p, 'accept')
  }
  const reject = (i: Needs | undefined) => {
    if (!i || i.type === 'stale') return
    if (i.proposal.verb === 'Review') { setOpen(i.proposal.id); window.setTimeout(() => noteRef.current?.focus(), 60); return }
    decide(i.proposal, 'reject')
  }
  const move = (d: number) => { setOpen(null); setFocus(Math.max(0, Math.min(f + d, needs.length - 1))) }

  useHotkeys({
    j: () => move(1), ArrowDown: () => move(1), k: () => move(-1), ArrowUp: () => move(-1),
    a: () => primary(cur), x: () => reject(cur),
    e: () => { if (cur) setOpen(open === keyOf(cur) ? null : keyOf(cur)) },
    Escape: () => setOpen(null),
    '1': () => choose(0), '2': () => choose(1), '3': () => choose(2),
    d: () => { if (features.delegate && cur?.type === 'proposal') { if (cur.proposal.task) delegatedByTask.set(cur.proposal.task.id, cur.proposal.id); void delegateProposals([cur.proposal.id], toast) } },
    c: () => newRef.current?.focus(),
    v: () => { if (voice?.supported) voice.toggle() },
    z: () => { voice?.undo() },
  })
  function choose(n: number) {
    if (cur?.type !== 'proposal' || cur.proposal.kind !== 'question') return
    const o = cur.proposal.options?.[n]
    if (o) decide(cur.proposal, 'answer', { answer: o.key })
  }

  const submit = async () => {
    const t = text.trim()
    if (!t || posting) return
    // a leading ">" is a remark about what waits, not new work (it applies through the voice)
    if (t.startsWith('>')) {
      const remark = t.slice(1).trim()
      if (!remark || !voice) return
      setPosting(true)
      const got = await voice.say(remark).finally(() => setPosting(false))
      if (got === 'matched') setText('')
      else toast.show(got === 'failed' ? 'Couldn’t check against Needs you' : `Nothing waiting here matched “${remark}”`)
      return
    }
    setPosting(true)
    if (await giveWork(t)) setText('')
    setPosting(false)
  }

  const proposalRow = (p: Proposal, at: number) => {
    const v = voice?.items[p.id]
    const review = p.verb === 'Review'
    const label = verbOf(p)
    const heard: Verb | undefined = v && {
      label: voiceLabel(v.intent, v.phase, review), testid: v.phase === 'heard' ? 'voice-yes' : 'voice-undo',
      run: v.phase === 'heard' ? () => voice?.confirm(p.id) : () => voice?.undo(p.id), disabled: v.phase === 'resolved',
    }
    const [mark, tone] = WARN[p.kind] ?? [null, undefined]
    return (
      <Row
        key={p.id} testid={`proposal-${p.kind}`} mark={mark} tone={tone} title={p.title}
        facts={[p.project?.name, placedBy(p.task), ago(p.created_at)]}
        focused={(at === f && !open) || !!v}
        verb={heard ?? { label, testid: 'verb', run: () => { setFocus(at); if (p.kind === 'question') setOpen(p.id); else primary({ type: 'proposal', proposal: p }) } }}
        open={open === p.id} onOpen={() => { setFocus(at); setOpen(open === p.id ? null : p.id) }}
        attrs={{
          'data-proposal-id': p.id, 'data-task-host': p.task?.id, 'data-voice': v?.phase,
          ...menuOn(() => v ? [] : [
            { label, run: () => primary({ type: 'proposal', proposal: p }), testid: 'menu-verb' },
            review ? { label: 'Send back', run: () => reject({ type: 'proposal', proposal: p }) } : { label: 'Dismiss', run: () => decide(p, 'reject'), testid: 'menu-dismiss' },
          ]),
        }}
      >
        <ProposalSheet p={p} noteRef={noteRef} onDecide={(d, extra) => decide(p, d, extra)} />
      </Row>
    )
  }

  const staleRow = (t: TaskRow, minutes: number, at: number) => (
    <Row
      key={`stale:${t.id}`} testid="proposal-stale" state="waiting" title={t.title}
      facts={[t.project.name, placedBy(t), `quiet ${hours(minutes)}`]} focused={at === f && !open}
      verb={{ label: 'Open', testid: 'verb', run: () => { setFocus(at); setOpen(`stale:${t.id}`) } }}
      open={open === `stale:${t.id}`} onOpen={() => { setFocus(at); setOpen(open === `stale:${t.id}` ? null : `stale:${t.id}`) }}
      attrs={{ 'data-task-id': t.id, ...menuOn(() => taskVerbs(t, () => setOpen(`stale:${t.id}`))) }}
    >
      <TaskSheet t={t} summary={t.latest_checkpoint?.summary} />
    </Row>
  )

  const taskRow = (t: TaskRow) => (
    <Row
      key={t.id} testid="task-row" state={STATE[t.status]} mark={null} title={t.title}
      facts={[t.project.name, placedBy(t), ago(t.latest_checkpoint?.created_at ?? t.created_at)]}
      open={open === t.id} onOpen={() => setOpen(open === t.id ? null : t.id)}
      attrs={{ 'data-task-id': t.id, ...menuOn(() => taskVerbs(t, () => setOpen(t.id))) }}
    >
      <TaskSheet t={t} summary={t.latest_checkpoint?.summary} />
    </Row>
  )

  const doneRow = (d: DoneItem) => {
    const pid = d.proposal_id ?? delegatedByTask.get(d.task.id)
    const undo = d.delegated && pid && features.reopen ? { label: 'Undo', run: () => void reopenProposal(pid, toast) } : null
    return (
      <Row
        key={d.task.id} testid="task-row" state="done" title={d.task.title} facts={[d.task.project.name, clock(d.finished_at)]}
        open={open === `d:${d.task.id}`} onOpen={() => setOpen(open === `d:${d.task.id}` ? null : `d:${d.task.id}`)}
        attrs={{ 'data-task-id': d.task.id, ...menuOn(() => [...taskVerbs({ ...d.task, status: 'done' }, () => setOpen(`d:${d.task.id}`)), undo]) }}
      >
        <TaskSheet t={{ ...d.task, status: 'done' }} done summary={d.summary.split(' · auto: ')[0]}
          details={[
            d.auto && { label: 'Passed by', value: d.summary.split(' · auto: ')[1] ?? 'a rule you confirmed', testid: 'auto-tag' },
            d.delegated && { label: 'Reviewer', value: d.reason ?? 'decided it', testid: 'delegated' },
          ]} />
      </Row>
    )
  }

  const resultRow = (r: ResultT) => (
    <Row
      key={r.id} testid="result" mark={null} title={r.title} facts={[r.project?.name, ago(r.created_at)]}
      open={open === `r:${r.id}`} onOpen={() => setOpen(open === `r:${r.id}` ? null : `r:${r.id}`)}
      attrs={r.task ? { 'data-task-id': r.task.id } : undefined}
    >
      <Sheet show={<Result files={r.kind === 'file' ? [r] : []} text={r.kind === 'file' ? null : r.summary} />} />
    </Row>
  )

  const capped = <T,>(key: string, xs: T[]) => (all[key] ? xs : xs.slice(0, CAP))
  const more = (key: string, n: number) => n > CAP && !all[key]
    ? <Row key="more" mark={null} title={`${n - CAP} more`} testid={`${key}-more`} onOpen={() => setAll((a) => ({ ...a, [key]: true }))} />
    : null

  const modelOpen = open === 'model' || (!!empty && open === null)
  // what is open here is not repeated in the overlay
  const shownKey = noModel && modelOpen ? 'model' : open
  useEffect(() => { hud.shown(shownKey); return () => hud.shown(null) }, [shownKey])
  return (
    <div className={keyNav ? 'keynav' : undefined} data-testid="home">
      <Page onFiles={drop.take}>
        <h1 className="sr-only">Home</h1>
        <Field
          value={text} onChange={setText} onEnter={() => void submit()} disabled={posting} inputRef={newRef} testid="new-input"
          placeholder="New task" describe="New task, project: name to propose a project, or > to say what you decided"
          end={<>
            {text.trim() && <Button primary label="Create" testid="new-send" onClick={() => void submit()} disabled={posting}><ArrowUp size={15} /></Button>}
            {voice?.supported && (
              <Button label={voice.listening ? 'Stop listening' : 'Talk'} testid="mic" pressed={voice.listening} onClick={voice.toggle}>
                <Glass name="mic" tone="accent" size={18} />
              </Button>
            )}
            {!(empty && !broughtShown) && <Button testid="home-add" pressed={adding} onClick={() => setAdding((a) => !a)}>Add</Button>}
          </>}
        />
        {noModel && (
          // first things first: nothing runs until a model is connected, so it leads, open
          <Section title="Model" mark="sparkle" tone="accent" testid="home-first">
            <ModelRow own testid="home-model" open={modelOpen} focused onOpen={() => setOpen(modelOpen ? 'model-shut' : 'model')} />
          </Section>
        )}
        {(drop.ways || drop.rows.length > 0) && (
          <Section title="Bring in" mark="inbox" testid="drop-list">
            {drop.ways}
            {drop.rows}
          </Section>
        )}
        <Brought onShown={setBroughtShown} />
        {error && !data && <p className="k-empty" data-testid="home-error">Home could not load.</p>}

        {needs.length > 0 && (
          <Section
            title="Needs you" mark="bell" tone="accent" testid="needs-you"
            control={<HandOver live={needs} />}
          >
            {shown.map((i, at) => (i.type === 'stale' ? staleRow(i.task, i.minutes_silent, at) : proposalRow(i.proposal, at)))}
            {needs.length > shown.length && <Row key="more" mark={null} title={`${needs.length - shown.length} more`} testid="needs-you-more" onOpen={() => setAll((a) => ({ ...a, needs: true }))} />}
          </Section>
        )}

        {!!data?.later?.length && (
          <Section title="Later" mark="hourglass" testid="later">
            {data.later.map((l) => (
              <Row key={l.proposal_id} testid="later-row" mark={null} title={l.title} facts={[l.project?.name, l.until ? ago(l.until) : null]}
                verb={{ label: 'Back', testid: 'later-back', run: () => void api.later(l.proposal_id, { back: true }).catch(toast.error).finally(refreshAll) }} />
            ))}
          </Section>
        )}

        {!!data?.in_flight.length && (
          <Section title="In progress" mark="clock" testid="in-flight">
            {capped('flight', data.in_flight).map(taskRow)}
            {more('flight', data.in_flight.length)}
          </Section>
        )}

        {!!(data?.done_today.length || data?.decided_today?.length) && (
          <Section title="Done today" mark="badge" tone="green" testid="done-today">
            {(data.decided_today ?? []).map((d) => (
              <Row key={d.proposal_id} testid="voice-receipt" state="done" title={d.title} facts={[d.project?.name, clock(d.decided_at)]} />
            ))}
            {capped('done', data.done_today).map(doneRow)}
            {more('done', data.done_today.length)}
          </Section>
        )}

        {results.length > 0 && (
          <Section title="Results" mark="file" testid="results">
            {capped('results', results).map(resultRow)}
            {more('results', results.length)}
          </Section>
        )}
      </Page>
    </div>
  )
}

/** The section's one control: what the reviewer may decide for you, handed over in one press. */
function HandOver({ live }: { live: Needs[] }) {
  const toast = useToast()
  const hidden = useHidden()
  const { data, error } = usePoll<DelegatePreview>(isMissing('delegate') ? null : 'delegate-preview', api.delegatePreview, 6000)
  useEffect(() => { if (statusOf(error) === 404 || statusOf(error) === 405) markMissing('delegate') }, [error])
  const ids = (data?.eligible ?? []).filter((e) => !hidden.has(e.proposal_id)).map((e) => e.proposal_id)
  if (!ids.length) return null
  const run = () => {
    for (const i of live) if (i.type === 'proposal' && i.proposal.task && ids.includes(i.proposal.id)) delegatedByTask.set(i.proposal.task.id, i.proposal.id)
    void delegateProposals(ids, toast)
  }
  return <Button testid="delegate" onClick={run}>Hand over {ids.length}</Button>
}

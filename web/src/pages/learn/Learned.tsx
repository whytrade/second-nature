// What it learned from your own sessions, from the kit (web/src/kit). A skill is a row: its
// name, where it came from, one verb. It opens in place to what it produces: each time the
// agent tried it again, shown as the thing itself (kit/forms), with yours as a row to open
// beside them, and the decision: Accept · Send back (your words shape the next version) ·
// Drop. Every press says what it did and can be taken back from there. Polls while it
// works; nothing streams, nothing slides in from the side.
import { useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { api } from '../../api/client'
import type { LearnDetail, LearnItem, LearnOverview, LearnSkill, LearnStatus, LearnSuggestion, LearnTry, LearnVerdict, LearnVersion } from '../../api/types'
import { refresh, usePoll } from '../../lib/poll'
import { useToast } from '../../lib/toast'
import { Button, Field, Pick, Row, Section, Sheet, type Detail, type State, type Verb } from '../../kit'
import { Result } from '../../kit/forms/Result'
import { dayOf, SessionSheet } from '../intake/Kept'

const after = () => { refresh('learn'); refresh(/^learn:/); refresh(/^learn-of:/); refresh('learn-suggestions') }

const SAID: Record<LearnVerdict, string> = { match: 'Same as yours', close: 'Nearly the same', miss: 'Differs', broken: 'Didn’t run' }
const VERDICT: Record<LearnVerdict, State> = { match: 'done', close: 'waiting', miss: 'failed', broken: 'failed' }
const STATUS: Record<LearnStatus, State> = { working: 'running', waiting: 'waiting', accepted: 'idle', stopped: 'failed', cannot: 'idle', dropped: 'idle' }
const versionName = (v: LearnVersion) => (v.made_by === 'person' ? 'Your edit' : `Version ${v.n}`)
const and = (xs: (string | number)[]) => (xs.length < 2 ? xs.join('') : `${xs.slice(0, -1).join(', ')} and ${xs[xs.length - 1]}`)

type Undo = { label: string; run: () => Promise<unknown> }

/** The presses on a skill: each says what it did, with the press that takes it back. */
function usePress() {
  const toast = useToast()
  const [busy, setBusy] = useState<string | null>(null)
  const run = async (id: string, f: () => Promise<unknown>, said: string, undo?: Undo) => {
    setBusy(id)
    try {
      await f()
      toast.show(said, undo ? { action: { label: undo.label, run: () => { void undo.run().then(after, toast.error) } } } : undefined)
      return true
    } catch (e) { toast.error(e); return false } finally { setBusy(null); after() }
  }
  return {
    busy,
    accept: (id: string, name: string) => run(id, () => api.learnAccept(id), `Accepted: ${name}`, { label: 'Undo', run: () => api.learnUnaccept(id) }),
    takeBack: (id: string, name: string) => run(id, () => api.learnUnaccept(id), `Taken back: ${name}`, { label: 'Undo', run: () => api.learnAccept(id) }),
    drop: (id: string, name: string) => run(id, () => api.learnDrop(id), `Dropped: ${name}`, { label: 'Put back', run: () => api.learnRestore(id) }),
    restore: (id: string, name: string) => run(id, () => api.learnRestore(id), `Put back: ${name}`, { label: 'Undo', run: () => api.learnDrop(id) }),
    resume: (id: string, name: string) => run(id, () => api.learnResume(id), `Started again: ${name}`),
    sendBack: (id: string, name: string, words: string) => run(id, () => api.learnSendBack(id, words), `Sent back: ${name}`),
  }
}

type Item = { id: string; name: string; status: LearnStatus; facts: (string | null)[] }
const usedSaid = (s: LearnSkill) => (s.used.length ? `Used on ${s.used[0].ref}${s.used.length > 1 ? ` and ${s.used.length - 1} more` : ''}` : 'Not used yet')
const itemSaid = (x: LearnItem) => (x.status === 'cannot' ? 'Can’t be tried here' : x.status === 'waiting' ? x.line || x.doing : x.doing)

/** The skills learned from your sessions, then sessions worth learning from. */
export default function Learned() {
  const [params, setParams] = useSearchParams()
  const open = params.get('learn')
  const setOpen = (id: string | null) => setParams((p) => { const n = new URLSearchParams(p); if (id) n.set('learn', id); else n.delete('learn'); return n }, { replace: true })
  const [fast, setFast] = useState(false)
  const { data, error } = usePoll<LearnOverview>('learn', api.learned, fast ? 2000 : 15000)
  useEffect(() => { if (data) setFast(data.working) }, [data])
  const sugg = usePoll<{ sessions: LearnSuggestion[] }>('learn-suggestions', api.learnSuggestions, 60000)
  const press = usePress()
  const [dropped, setDropped] = useState(false)

  // one asked for by address (from a session being read) is brought into view
  const ready = !!data
  useEffect(() => {
    if (open && ready) window.setTimeout(() => document.querySelector(`[data-learn-id="${CSS.escape(open)}"]`)?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }), 80)
  }, [open, ready])

  const rows: Item[] = [
    ...(data?.items ?? []).map((x) => ({ id: x.id, name: x.name, status: x.status, facts: [x.source.project || x.source.machine, itemSaid(x)] })),
    ...(data?.skills ?? []).map((s) => ({ id: s.id, name: s.name, status: 'accepted' as const, facts: [s.source.project || s.source.machine, usedSaid(s)] })),
  ]
  const suggestions = sugg.data?.sessions ?? []
  const gone = data?.dropped ?? []
  const verbOf = (x: Item): Verb | undefined => {
    const busy = press.busy === x.id
    if (x.status === 'waiting') return { label: 'Accept', run: () => void press.accept(x.id, x.name), busy, testid: 'learn-accept' }
    if (x.status === 'stopped') return { label: 'Start again', run: () => void press.resume(x.id, x.name), busy, testid: 'learn-resume' }
    if (x.status === 'cannot' || x.status === 'accepted') return { label: 'Drop', run: () => void press.drop(x.id, x.name), busy, testid: 'learn-drop' }
    return undefined
  }

  return (
    <>
      {(rows.length > 0 || gone.length > 0 || (error && !data)) && (
        <Section title="From your sessions" mark="book" count={rows.length} testid="learned"
          empty={error && !data ? 'This could not load.' : undefined}>
          {rows.map((x) => (
            <Row
              key={x.id} testid="learn-item" state={STATUS[x.status]} mark={x.status === 'accepted' ? 'book' : null}
              title={x.name} facts={x.facts} verb={verbOf(x)}
              open={open === x.id} onOpen={() => setOpen(open === x.id ? null : x.id)}
              attrs={{ 'data-learn-id': x.id, 'data-status': x.status }}
            >
              <LearnSheet id={x.id} />
            </Row>
          ))}
          {gone.length > 0 && (
            <Row mark={null} title="Dropped" facts={[String(gone.length)]} testid="learn-dropped" open={dropped} onOpen={() => setDropped((o) => !o)}>
              <Sheet>
                {gone.map((x) => (
                  <Row key={x.id} mark={null} title={x.name} testid="learn-dropped-row"
                    verb={{ label: 'Put back', run: () => void press.restore(x.id, x.name), busy: press.busy === x.id, testid: 'learn-put-back' }} />
                ))}
              </Sheet>
            </Row>
          )}
        </Section>
      )}
      {suggestions.length > 0 && <Suggestions rows={suggestions} onStarted={setOpen} />}
    </>
  )
}

/** One skill, opened: what it produces, as itself; what it came from; the decision. */
function LearnSheet({ id }: { id: string }) {
  const [fast, setFast] = useState(true)
  const { data: d, error } = usePoll<LearnDetail>(`learn:${id}`, () => api.learning(id), fast ? 1500 : 10000)
  useEffect(() => { if (d) setFast(d.working) }, [d])
  const nav = useNavigate()
  const press = usePress()
  const [picked, setPicked] = useState<string | null>(null)
  const [shut, setShut] = useState<Set<string>>(() => new Set())
  const [yours, setYours] = useState(false)
  const [skill, setSkill] = useState(false)
  const [words, setWords] = useState('')
  // a new version came: show it, not the one picked before
  const count = d?.versions.length ?? 0
  useEffect(() => { setPicked(null) }, [count])

  if (!d) return <Sheet text={error ? 'This could not open.' : null} />
  const ids = d.versions.map((x) => x.id)
  const vid = picked && ids.includes(picked) ? picked : d.shown_version_id ?? d.current_version_id
  const v = d.versions.find((x) => x.id === vid) ?? null
  const tries = v ? d.tries[v.id] ?? [] : []
  const busy = press.busy === d.id

  // tries that came out the same are shown once
  const groups: { ks: number[]; t: LearnTry }[] = []
  for (const t of tries) {
    const g = groups.find((x) => x.t.output === t.output && x.t.verdict === t.verdict && x.t.divergence === t.divergence && (x.t.asked ?? '') === (t.asked ?? ''))
    if (g) g.ks.push(t.k)
    else groups.push({ ks: [t.k], t })
  }
  const flip = (k: string) => setShut((s) => { const n = new Set(s); if (n.has(k)) n.delete(k); else n.add(k); return n })
  const asText = (text: string) => (d.kind === 'repo' && /^(diff --git|\+\+\+ |--- )/m.test(text) ? { kind: 'diff' as const, text } : { kind: 'document' as const, text })

  const send = () => { const w = words.trim(); if (w) void press.sendBack(d.id, d.name, w).then((ok) => { if (ok) setWords('') }) }
  const drop: Verb = { label: 'Drop', run: () => void press.drop(d.id, d.name), busy, testid: 'learn-drop' }
  const deciding = d.status === 'waiting' && d.can.decide
  const verbs: Verb[] = deciding
    ? words.trim()
      ? [{ label: 'Send back', run: send, busy, testid: 'learn-send' }, { label: 'Accept', run: () => void press.accept(d.id, d.name), busy, testid: 'learn-accept' }]
      : [{ label: 'Accept', run: () => void press.accept(d.id, d.name), busy, testid: 'learn-accept' }, drop]
    : d.status === 'accepted' ? [{ label: 'Take back', run: () => void press.takeBack(d.id, d.name), busy, testid: 'learn-unaccept' }, drop]
      : d.status === 'stopped' ? [{ label: 'Start again', run: () => void press.resume(d.id, d.name), busy, testid: 'learn-resume' }, drop]
        : d.status === 'dropped' ? [{ label: 'Put back', run: () => void press.restore(d.id, d.name), busy, testid: 'learn-restore' }]
          : d.can.drop ? [drop] : []

  const details: Detail[] = []
  if (v && v.n > 1 && v.change) {
    details.push({ label: versionName(v), testid: 'learn-change',
      value: `${v.instruction ? `You said “${v.instruction}”. ` : ''}${v.change}${v.worse ? ' It did worse, so the next one started from the version before.' : ''}` })
  }
  if (d.used.length) {
    details.push({ label: 'Used on', value: d.used.map((u) => <Button key={u.task_id} testid="learn-used" onClick={() => nav(`/?task=${encodeURIComponent(u.task_id)}`)}>{u.ref}</Button>) })
  }

  return (
    <Sheet
      text={d.status === 'cannot' ? d.reason : null}
      details={details}
      verbs={verbs}
      show={<>
        {d.versions.length > 1 && (
          <Pick testid="learn-version" options={d.versions.map((x) => ({ value: x.id, label: versionName(x) }))} value={v?.id ?? null} onChange={setPicked} />
        )}
        <div>
          <Row testid="learn-yours" mark={null} title="Yours" facts={[d.source.title || d.source.project]} open={yours} onOpen={() => setYours((o) => !o)}>
            <Sheet show={<>
              <p className="k-text" data-testid="learn-asked">{d.opener}</p>
              {d.result && <Result form={asText(d.result)} />}
            </>} />
          </Row>
          {groups.map(({ ks, t }) => {
            const key = `${v?.id}:${ks[0]}`
            const missed = t.checks.filter((c) => !c.pass).map((c) => d.criteria.find((x) => x.id === c.id)?.text).filter((x): x is string => !!x)
            return (
              <Row
                key={key} testid="learn-try" title={ks.length === 1 ? `Try ${ks[0]}` : `Tries ${and(ks)}`}
                state={t.verdict ? VERDICT[t.verdict] : d.working ? 'running' : 'idle'} mark={null}
                facts={[t.verdict && <span data-testid="learn-verdict">{SAID[t.verdict]}</span>, t.divergence && <span data-testid="learn-divergence">{t.divergence}</span>]}
                open={!shut.has(key)} onOpen={() => flip(key)}
              >
                <Sheet
                  show={t.output ? <Result form={asText(t.output)} /> : null}
                  text={t.output ? null : t.asked ? `It asked instead: ${t.asked}` : 'It gave nothing back.'}
                  details={([
                    missed.length > 0 && { label: 'Missed', value: missed.join(' · ') },
                    !!t.problems && { label: 'Problems', value: t.problems },
                    d.kind === 'repo' && !!t.checked && { label: 'Checked', value: t.checked },
                  ] as (Detail | false)[]).filter((x): x is Detail => !!x)}
                />
              </Row>
            )
          })}
          {v && <SkillText d={d} v={v} open={skill} onOpen={() => setSkill((o) => !o)} />}
        </div>
      </>}
    >
      {deciding && <Field value={words} onChange={setWords} placeholder="What should change" describe="What should change in the next version" testid="learn-words" onEnter={send} />}
    </Sheet>
  )
}

/** The skill's own words, as the agents read them: changed in place, saved as your version. */
function SkillText({ d, v, open, onOpen }: { d: LearnDetail; v: LearnVersion; open: boolean; onOpen: () => void }) {
  const toast = useToast()
  const [text, setText] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => { setText(null) }, [v.id])
  const now = text ?? v.text
  const changed = now !== v.text && now.trim() !== ''
  const save = async () => {
    setBusy(true)
    try { await api.learnEdit(d.id, now); setText(null); toast.show('Saved as your version') } catch (e) { toast.error(e) } finally { setBusy(false); after() }
  }
  return (
    <Row testid="learn-skill" mark={null} title="The skill" facts={[versionName(v)]} open={open} onOpen={onOpen}>
      {d.can.edit ? (
        <Sheet verbs={changed ? [{ label: 'Save', run: () => void save(), busy, testid: 'learn-edit-save' }, { label: 'Cancel', run: () => setText(null) }] : []}>
          <Field lines={Math.min(24, Math.max(8, now.split('\n').length + 1))} value={now} onChange={setText} describe="The skill’s words" testid="learn-edit-text" />
        </Sheet>
      ) : <Sheet show={<Result form={{ kind: 'document', text: v.text }} />} />}
    </Row>
  )
}

/** Sessions worth learning from: only shown; nothing starts unasked. One opens in place to
 *  the session itself. */
function Suggestions({ rows, onStarted }: { rows: LearnSuggestion[]; onStarted: (id: string) => void }) {
  const toast = useToast()
  const [busy, setBusy] = useState<string | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const start = async (s: LearnSuggestion) => {
    setBusy(s.session_id)
    try {
      const d = await api.learnFrom(s.session_id)
      toast.show(`Learning from ${s.title}`, { action: { label: 'Undo', run: () => { void api.learnDrop(d.id).then(after, toast.error) } } })
      onStarted(d.id)
    } catch (e) { toast.error(e) } finally { setBusy(null); after() }
  }
  return (
    <Section title="Sessions to learn from" mark="message" testid="learn-suggestions">
      {rows.map((s) => {
        const verb: Verb = { label: 'Learn from this', run: () => void start(s), busy: busy === s.session_id, testid: 'learn-start' }
        return (
          <Row key={s.session_id} testid="learn-suggestion" mark={null} title={s.title} facts={[s.project, dayOf(s.started_at)]} verb={verb}
            open={open === s.session_id} onOpen={() => setOpen((o) => (o === s.session_id ? null : s.session_id))}>
            <SessionSheet id={s.session_id} />
          </Row>
        )
      })}
    </Section>
  )
}

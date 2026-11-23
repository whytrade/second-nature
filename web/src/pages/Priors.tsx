// What it learned, from the kit (web/src/kit): skills learned from your own sessions first
// (learn/Learned), then what was picked up from your decisions, folded away. A setting is a
// row: its name, its value, one verb (Confirm a guess, Forget a confirmed one); it opens in
// place to why, where it applies, and the rest of its verbs. How things get done here is a
// guess per kind of job, read-only: forgetting is its one verb. Every press can be taken back
// on the server: its toast has one Undo; later, what was forgotten waits in Forgotten (Put back).
import { useState, type ReactNode } from 'react'
import { api, type Facet } from '../api/client'
import type { ForgottenPrior, PriorDone, PriorField } from '../api/types'
import { usePoll, mutate, refresh } from '../lib/poll'
import { useToast } from '../lib/toast'
import { fmtValue, parseLike } from '../lib/format'
import { Button, Field, Page, Pick, Row, Section, Sheet, type Detail, type Verb } from '../kit'
import { Result } from '../kit/forms/Result'
import Learned from './learn/Learned'

type PriorsData = { fields: PriorField[]; facets: Facet[]; forgotten?: ForgottenPrior[] }

/** Show the server's answer on the row at once: a forgotten field leaves the list, anything else takes its place. */
const put = (r: PriorField) => mutate<PriorsData>('priors', (d) => {
  const rest = d.fields.filter((x) => x.id !== r.id)
  return { ...d, fields: r.forgotten ? rest : d.fields.some((x) => x.id === r.id) ? d.fields.map((x) => x.id === r.id ? r : x) : [...rest, r],
    forgotten: (d.forgotten ?? []).filter((x) => x.id !== r.id || r.forgotten) }
})
const after = () => { refresh('priors'); refresh('home'); refresh('packs') }
const said = (verb: string, label: string, kept: string[] = []) => [`${verb}: ${label}`, ...kept].join('. ')

/** A press's toast: what happened, plus one Undo that takes it back on the server. */
function useTell() {
  const toast = useToast()
  const undo = async (d: PriorDone, label: string, back?: () => void) => {
    try { const r = await api.undoPrior(d.id, d.undo!); back?.(); put(r); toast.show(said('Undone', label, r.kept)) }
    catch (e) { toast.error(e) } finally { after() }
  }
  const tell = (d: PriorDone, verb: string, label: string, back?: () => void) => {
    put(d)
    toast.show(said(verb, label, d.kept), d.undo ? { action: { label: 'Undo', run: () => void undo(d, label, back) } } : undefined)
  }
  return { tell, error: toast.error, show: toast.show }
}

// How a kind of job gets done here: learned from work that went through as first handed in.
const HOW = 'how'
type How = { when?: string; steps?: string[]; avoid?: string[] }
const howOf = (f: PriorField): How => (f.value && typeof f.value === 'object' ? f.value as How : {})

export default function Priors({ lead }: { lead?: ReactNode }) {
  return (
    <Page title={lead ? 'Settings' : 'What it learned'} testid="priors-page">
      {lead}
      <Learned />
      <Decisions />
    </Page>
  )
}

/** What was picked up from your decisions: shown, with a way to fold it. */
function Decisions() {
  const { data } = usePoll<PriorsData>('priors', api.priors, 6000)
  const [open, setOpen] = useState(true)
  const [forgotten, setForgotten] = useState(false)
  const order = (data?.facets ?? []).map((f) => f.key)
  const live = (data?.fields ?? []).filter((x) => x.trust !== 'stale')
  const fields = live.filter((x) => x.facet !== HOW).sort((a, b) => (order.indexOf(a.facet) + 1 || 99) - (order.indexOf(b.facet) + 1 || 99))
  const how = live.filter((x) => x.facet === HOW && ((howOf(x).steps ?? []).length > 0 || (howOf(x).avoid ?? []).length > 0))
  const gone = data?.forgotten ?? []
  const n = fields.length + how.length
  if (!n && !gone.length) return null
  return (
    <Section title="From your decisions" mark="lightbulb" count={n} testid="learn-old"
      control={<Button pressed={open} onClick={() => setOpen((o) => !o)} testid="learn-old-toggle">{open ? 'Hide' : 'Show'}</Button>}>
      {open && how.map((f) => <HowRow key={f.id} f={f} />)}
      {open && fields.map((f) => <PriorRow key={f.id} f={f} />)}
      {open && gone.length > 0 && (
        <Row mark={null} title="Forgotten" facts={[String(gone.length)]} testid="priors-forgotten" open={forgotten} onOpen={() => setForgotten((o) => !o)}>
          <Sheet>{gone.map((f) => <ForgottenRow key={f.id} f={f} />)}</Sheet>
        </Row>
      )}
    </Section>
  )
}

function PriorRow({ f }: { f: PriorField }) {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState('')
  const [gone, setGone] = useState(false)
  const { tell, error } = useTell()

  const confirm = async (value?: unknown) => {
    mutate<PriorsData>('priors', (d) => ({
      ...d, fields: d.fields.map((x) => x.id === f.id ? { ...x, trust: 'confirmed', confirmed_value: value ?? x.value, value: value ?? x.value } : x),
    }))
    try { tell(await api.confirmPrior(f.id, value), 'Confirmed', f.label) } catch (e) { error(e) } finally { after() }
  }
  const unconfirm = async () => {
    mutate<PriorsData>('priors', (d) => ({
      ...d, fields: d.fields.map((x) => x.id === f.id ? { ...x, trust: 'derived', confirmed_value: null, confirmed_at: null, value: x.derived_value } : x),
    }))
    try { tell(await api.unconfirmPrior(f.id), 'Unconfirmed', f.label) } catch (e) { error(e) } finally { after() }
  }
  const forget = async () => {
    setGone(true)
    try { tell(await api.forgetPrior(f.id), 'Forgot', f.label, () => setGone(false)) } catch (e) { setGone(false); error(e) } finally { after() }
  }
  const commit = () => {
    const v = parseLike(text, f.value)
    setText('')
    if (text.trim() && JSON.stringify(v) !== JSON.stringify(f.value)) void confirm(v)
  }
  if (gone) return null

  const confirmV: Verb = { label: 'Confirm', run: () => void confirm(), testid: 'prior-confirm' }
  const forgetV: Verb = { label: 'Forget', run: () => void forget(), testid: 'prior-forget' }
  const contested = f.trust === 'contested'
  const verbs: Verb[] = text.trim() ? [{ label: 'Confirm', run: commit, testid: 'prior-edit-save' }, { label: 'Cancel', run: () => setText('') }]
    : f.trust === 'confirmed' ? [{ label: 'Unconfirm', run: () => void unconfirm(), testid: 'prior-unconfirm' }, forgetV]
      : contested ? [forgetV] : [confirmV, forgetV]
  const from = f.evidence.map((e) => e.title)
  const details: Detail[] = [
    { label: 'Seen in', value: `${f.support} of ${f.total}` },
    { label: 'Applies to', value: f.scope_label },
    { label: 'Used as', value: f.mode === 'hard' ? 'A setting' : 'Guidance', testid: 'prior-mode' },
    ...(from.length ? [{ label: 'From', value: from.length > 3 ? `${from.slice(0, 3).join(', ')} and ${from.length - 3} more` : from.join(', ') }] : []),
  ]
  return (
    <Row
      testid="prior-row" state={f.trust === 'confirmed' ? 'done' : contested ? 'waiting' : 'idle'} mark={null}
      title={f.label} facts={[fmtValue(f.value), f.scope_kind === 'org' ? null : f.scope_label]}
      verb={f.trust === 'confirmed' ? forgetV : contested ? undefined : confirmV}
      open={open} onOpen={() => setOpen((o) => !o)} attrs={{ 'data-trust': f.trust }}
    >
      <Sheet text={f.reason} details={details} verbs={verbs}>
        {contested && (
          <Pick testid="keep" value={null} onChange={(k) => void confirm(k === 'confirmed' ? f.confirmed_value : f.derived_value)}
            options={[{ value: 'confirmed', label: fmtValue(f.confirmed_value) }, { value: 'derived', label: fmtValue(f.derived_value) }]} />
        )}
        <Field value={text} onChange={setText} placeholder="New value" describe={`New value for ${f.label}`} testid="prior-edit-input" onEnter={commit} />
      </Sheet>
    </Row>
  )
}

function HowRow({ f }: { f: PriorField }) {
  const [open, setOpen] = useState(false)
  const [gone, setGone] = useState(false)
  const { tell, error } = useTell()
  const v = howOf(f)
  const when = v.when || f.label
  const forget = async () => {
    setGone(true)
    try { tell(await api.forgetPrior(f.id), 'Forgot', when, () => setGone(false)) } catch (e) { setGone(false); error(e) } finally { after() }
  }
  if (gone) return null
  const text = [
    ...(v.steps ?? []).map((s, i) => `${i + 1}. ${s}`),
    ...((v.avoid ?? []).length ? ['', '## Asked for', ...(v.avoid ?? []).map((a) => `- ${a}`)] : []),
  ].join('\n')
  const verb: Verb = { label: 'Forget', run: () => void forget(), testid: 'how-remove' }
  return (
    <Row testid="how-row" state={f.trust === 'confirmed' ? 'done' : 'idle'} mark={null} title={when}
      facts={[`${f.support} run${f.support === 1 ? '' : 's'}`, f.scope_kind === 'org' ? null : f.scope_label]}
      verb={verb} open={open} onOpen={() => setOpen((o) => !o)}>
      <Sheet show={<Result form={{ kind: 'document', text }} />} verbs={[verb]} />
    </Row>
  )
}

/** Forgotten, and can still be put back exactly as it was. */
function ForgottenRow({ f }: { f: ForgottenPrior }) {
  const { error, show } = useTell()
  const [busy, setBusy] = useState(false)
  const name = (f.facet === HOW && f.held && typeof f.held === 'object' && (f.held as How).when) || f.label
  const putBack = async () => {
    setBusy(true)
    try { const r = await api.undoPrior(f.id, f.undo); put(r); show(said('Put back', name, r.kept)) } catch (e) { error(e) } finally { setBusy(false); after() }
  }
  return (
    <Row testid="forgotten-row" mark={null} title={name} facts={[f.facet !== HOW ? fmtValue(f.held) : null, f.scope_kind === 'org' ? null : f.scope_label]}
      verb={{ label: 'Put back', run: () => void putBack(), busy, testid: 'put-back' }} />
  )
}

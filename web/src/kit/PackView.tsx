// Any view a pack declares (packs/<key>/views.toml), drawn from kit parts only: no pack
// ships interface code or styles. Mounted at /v/<pack>/<view>. Read once on open and again
// after a verb (each read runs the pack's read tool, audited): no clock pulls it.
import { useCallback, useEffect, useState } from 'react'
import { useParams } from 'react-router-dom'
import { ApiError } from '../api/client'
import { refresh } from '../lib/poll'
import { plainError, useToast } from '../lib/toast'
import { Button } from './Button'
import { Field } from './Field'
import { Page } from './Page'
import { Pick } from './Pick'
import { Row } from './Row'
import { Section } from './Section'
import { Sheet } from './Sheet'
import { views, type Ask, type RunResult, type ViewData, type ViewSection, type ViewVerb } from './views'

const SHOWN = 12

export function PackView({ pack, view }: { pack?: string; view?: string }) {
  const params = useParams()
  const p = pack ?? params.pack ?? ''
  const v = view ?? params.view ?? ''
  const [data, setData] = useState<ViewData | null>(null)
  const [error, setError] = useState<string | null>(null)
  // a page that is not here says why in the server's own sentence (to an owner: what in the
  // pack's files keeps it from showing)
  const load = useCallback(() => views.read(p, v).then((d) => { setData(d); setError(null) },
    (e) => setError(e instanceof ApiError && e.status === 404 && e.message ? e.message : plainError(e))), [p, v])
  useEffect(() => { setData(null); void load() }, [load])

  if (!data) return <Page>{error && <p className="k-empty">{error}</p>}</Page>
  return (
    <Page title={data.view.name} testid="pack-view">
      {data.sections.map((s) => <ViewSectionBlock key={`${p}/${v}/${s.key}`} pack={p} view={v} s={s} reload={load} />)}
    </Page>
  )
}

const initial = (ask: Ask[]) => Object.fromEntries(ask.map((a) => [a.name, a.value == null ? '' : String(a.value)]))

/** The input a verb asks for, as Fields and Picks generated from the tool's typed input. */
function AskFields({ ask, values, set }: { ask: Ask[]; values: Record<string, string>; set: (name: string, v: string) => void }) {
  return (
    <>
      {ask.map((a) => a.kind === 'pick'
        ? <Pick key={a.name} label={a.label} options={a.options ?? []} value={values[a.name] || null} onChange={(x) => set(a.name, x)} />
        : <Field key={a.name} label={a.label} type={a.kind === 'number' ? 'number' : 'text'} value={values[a.name] ?? ''} onChange={(x) => set(a.name, x)}
            min={a.minimum} max={a.maximum} step={a.step} />)}
    </>
  )
}

const said = (verb: ViewVerb, what: string, r: RunResult) =>
  r.status === 'needs_person' ? `${verb.label} waits for you: ${r.task}` : r.status === 'queued' ? `${verb.label} queued: ${r.task}` : `Done: ${what}`

function ViewSectionBlock({ pack, view, s, reload }: { pack: string; view: string; s: ViewSection; reload: () => Promise<void> }) {
  const toast = useToast()
  const [open, setOpen] = useState<number | null>(null)
  const [busy, setBusy] = useState<number | 'control' | null>(null)
  const [values, setValues] = useState<Record<string, string>>({})
  const [controlOpen, setControlOpen] = useState(false)
  const [all, setAll] = useState(false)
  const set = (name: string, x: string) => setValues((o) => ({ ...o, [name]: x }))
  const typed = (verb: ViewVerb) => Object.fromEntries(verb.ask.filter((a) => values[a.name] !== undefined && values[a.name] !== '')
    .map((a) => [a.name, a.kind === 'number' ? Number(values[a.name]) : values[a.name]]))

  const run = async (verb: ViewVerb, at: number | 'control') => {
    setBusy(at)
    try {
      const row = at === 'control' ? null : s.rows[at]
      const r = await views.run(pack, view, s.key, { row: row ? row.args : null, input: typed(verb) })
      toast.show(said(verb, row?.title ?? 'done', r))
      if (r.status !== 'ok') refresh('home')
      setOpen(null); setControlOpen(false)
      await reload()
    } catch (e) {
      toast.error(e)
    } finally {
      setBusy(null)
    }
  }
  const openRow = (i: number) => { setValues(initial(s.verb?.ask ?? [])); setOpen((o) => (o === i ? null : i)) }
  const press = (i: number) => { if (s.verb?.ask.length) { setValues(initial(s.verb.ask)); setOpen(i) } else if (s.verb) void run(s.verb, i) }
  const rows = all ? s.rows : s.rows.slice(0, SHOWN)

  return (
    <Section
      title={s.name} mark={s.mark ?? undefined} count={s.error ? undefined : s.rows.length}
      empty={s.error ?? 'Nothing here yet.'}
      control={s.control ? <Button busy={busy === 'control'} onClick={() => { if (s.control!.ask.length) { setValues(initial(s.control!.ask)); setControlOpen((o) => !o) } else void run(s.control!, 'control') }}>{s.control.label}</Button> : undefined}
    >
      {controlOpen && s.control && (
        <Sheet verbs={[{ label: s.control.label, run: () => void run(s.control!, 'control'), busy: busy === 'control' }, { label: 'Cancel', run: () => setControlOpen(false) }]}>
          <AskFields ask={s.control.ask} values={values} set={set} />
        </Sheet>
      )}
      {rows.map((r, i) => (
        <Row
          key={`${i}:${r.title}`} title={r.title} facts={r.facts}
          verb={s.verb ? { label: s.verb.label, run: () => press(i), busy: busy === i } : undefined}
          open={open === i} onOpen={() => openRow(i)}
        >
          <Sheet
            video={r.video} image={r.image} text={r.text} details={r.details}
            verbs={s.verb ? [{ label: s.verb.label, run: () => void run(s.verb!, i), busy: busy === i }] : []}
          >
            {s.verb && <AskFields ask={s.verb.ask} values={values} set={set} />}
          </Sheet>
        </Row>
      ))}
      {s.rows.length > SHOWN && !all && <Row title={`${s.rows.length - SHOWN} more`} onOpen={() => setAll(true)} />}
    </Section>
  )
}

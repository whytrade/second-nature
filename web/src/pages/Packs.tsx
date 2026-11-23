// Packs, from the kit (web/src/kit): local, vetted tool bundles. A pack is a row: its name,
// why it is suggested (when it is), how many tools, one verb (Install). It opens in place to
// what it does, its tools, what it needs on the server, and which tools always ask first.
import { useState, type ReactNode } from 'react'
import { api } from '../api/client'
import type { Pack } from '../api/types'
import { usePoll, mutate, refresh } from '../lib/poll'
import { plainError, useToast } from '../lib/toast'
import { Page, Row, Section, Sheet, type Detail, type Verb } from '../kit'

type PacksData = { packs: Pack[] }

/** Effects that always stop at a person, whatever was learned. */
const GATED = new Set(['send', 'spend', 'delete', 'publish'])
const SHOWN = 6

export default function Packs({ lead, more }: { lead?: ReactNode; more?: ReactNode }) {
  const { data, error } = usePoll<PacksData>('packs', api.packs, 8000)
  const packs = data?.packs ?? []
  const installed = packs.filter((p) => p.installed)
  const rest = packs.filter((p) => !p.installed).sort((a, b) => Number(b.suggested) - Number(a.suggested))
  return (
    <Page title={lead ? 'Settings' : 'Packs'} testid="packs-page">
      {lead}
      {error && !data && <p className="k-empty">{plainError(error)}</p>}
      {installed.length > 0 && <Section title="Installed" mark="puzzle" count={installed.length}>{installed.map((p) => <PackRow key={p.key} p={p} />)}</Section>}
      {rest.length > 0 && <Section title="Available" mark="download" count={rest.length}>{rest.map((p) => <PackRow key={p.key} p={p} />)}</Section>}
      {more}
    </Page>
  )
}

function PackRow({ p }: { p: Pack }) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(false)
  const [all, setAll] = useState(false)
  const install = async () => {
    setBusy(true)
    try {
      if (p.suggested && p.suggestion_field_id) await api.confirmPrior(p.suggestion_field_id)
      else await api.installPack(p.key)
      mutate<PacksData>('packs', (d) => ({ packs: d.packs.map((x) => x.key === p.key ? { ...x, installed: true, suggested: false } : x) }))
      toast.show(`Installed ${p.name}`)
    } catch (e) { toast.error(e) } finally { setBusy(false); refresh('packs'); refresh('priors') }
  }
  const verb: Verb | undefined = p.installed ? undefined : { label: 'Install', run: () => void install(), busy, testid: 'pack-install' }
  const missing = p.system_deps.filter((d) => !d.ok).map((d) => d.name)
  const short = (name: string) => name.replace(new RegExp(`^${p.key}\\.`), '')
  const gated = p.tools.filter((t) => GATED.has(t.effect)).map((t) => short(t.name))
  const tools = all ? p.tools : p.tools.slice(0, SHOWN)
  const details = ([
    p.system_deps.length > 0 && { label: 'Needs', value: p.system_deps.map((d) => `${d.name}${d.ok ? '' : ' (missing)'}`).join(', ') },
    gated.length > 0 && { label: 'Asks first', value: gated.join(', ') },
    { label: 'Version', value: p.version },
  ] as (Detail | false)[]).filter((x): x is Detail => !!x)
  return (
    <Row
      testid={`pack-${p.key}`} state={missing.length ? 'failed' : 'idle'} mark={null} title={p.name}
      facts={[
        p.suggested ? <span data-testid="pack-suggested"><span data-testid="pack-why">{p.why ?? 'Suggested'}</span></span> : null,
        `${p.tools.length} tool${p.tools.length === 1 ? '' : 's'}`,
        missing.length ? `Needs ${missing.join(', ')}` : null,
      ]}
      verb={verb} open={open} onOpen={() => setOpen((o) => !o)}
    >
      <Sheet
        details={details}
        verbs={verb ? [verb] : []}
        show={<>
          <p className="k-text">{p.description}</p>
          <div>
            {tools.map((t) => <Row key={t.name} mark={null} title={short(t.name)} facts={[t.description]} />)}
            {p.tools.length > SHOWN && !all && <Row mark={null} title={`${p.tools.length - SHOWN} more`} testid="pack-tools-count" onOpen={() => setAll(true)} />}
          </div>
        </>}
      />
    </Row>
  )
}

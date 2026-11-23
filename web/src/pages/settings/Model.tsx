// The model, from the kit: what is connected is one row (its mark, its name, the plan or
// "API key", the model), on Settings, and on Home while nothing is connected. Opened, the
// model is picked from the live list, and Change opens the connection in place: your plan
// (each plan a row with one verb), an API key, or a server of your own; per-task routes and
// the built-in model behind one quiet row once a model is connected.
import { useEffect, useState } from 'react'
import { api, type LlmSettings } from '../../api/client'
import type { PlanRow } from '../../api/types'
import { mutate, usePoll } from '../../lib/poll'
import { useSession } from '../../lib/session'
import { useToast } from '../../lib/toast'
import { Button, Field, Pick, Row, Sheet, type State, type Verb } from '../../kit'
import { AFTER, KNOWN_APPS, PICK_MAX, ProviderMark, WORKING, busyRow, readable, useConnect, useModels, type MarkOf, type Said } from './ModelConnect'

/** The model as saved, shared by every place that shows it. */
export const useLlm = (on = true) => usePoll<LlmSettings>(on ? 'llm' : null, api.llm, 60000).data
/** No model connected: the workspace runs on the built-in stand-in. */
export const unset = (c: LlmSettings | undefined) => !!c && c.provider === 'fake'

/** `own`: the row is its own section (Settings → Model), so its title is what is connected, not "Model". */
export function ModelRow({ open, onOpen, focused, own, testid = 'llm-now' }: { open: boolean; onOpen: () => void; focused?: boolean; own?: boolean; testid?: string }) {
  const { me } = useSession()
  const llm = useLlm()
  const [changing, setChanging] = useState(false)
  useEffect(() => { if (!open) setChanging(false) }, [open])
  const owner = me?.user.role === 'owner'
  if (!llm) return <Row mark="sparkle" tone="accent" title={own ? null : 'Model'} testid={testid} />
  const saved = (c: LlmSettings) => { mutate<LlmSettings>('llm', () => c); setChanging(false) }
  if (unset(llm)) {
    return (
      <Row mark="sparkle" tone="accent" title={own ? 'Not connected' : 'Model'} facts={[own ? null : 'Not connected']} testid={testid} focused={focused && !open}
        verb={owner ? { label: 'Connect', run: onOpen, testid: 'llm-connect' } : undefined} open={open} onOpen={owner ? onOpen : undefined}>
        <Connect onSaved={saved} />
      </Row>
    )
  }
  return <Connected cfg={llm} owner={owner} open={open} onOpen={onOpen} changing={changing} onChange={setChanging} onSaved={saved} own={own} testid={testid} />
}

function Connected({ cfg, owner, open, onOpen, changing, onChange, onSaved, own, testid }: {
  cfg: LlmSettings; owner: boolean; open: boolean; onOpen: () => void; changing: boolean; onChange: (on: boolean) => void; onSaved: (c: LlmSettings) => void; own?: boolean; testid: string
}) {
  const toast = useToast()
  const m = useModels(cfg)
  const [busy, setBusy] = useState(false)
  const names = Object.fromEntries(m.models.flatMap((x) => (x.name ? [[x.id, x.name]] : [])))
  const pick = async (id: string) => {
    if (id === m.value) return
    setBusy(true)
    try {
      onSaved(await api.putLlm(cfg.provider === 'cli' ? { provider: 'cli', cli: cfg.cli, default_model: id } : { default_model: id }))
      toast.show('Saved')
    } catch (e) { toast.error(e) } finally { setBusy(false) }
  }
  return (
    <Row mark={<ProviderMark p={m.mark} />} title={own ? <span data-testid="llm-provider">{m.name}</span> : 'Model'} testid={testid}
      facts={[own ? null : <span data-testid="llm-provider">{m.name}</span>, m.tier, m.value ? readable(m.value, names) : null]}
      open={open} onOpen={owner ? onOpen : undefined} attrs={{ 'data-provider': m.tile?.key ?? 'own' }}>
      {changing ? <Connect onSaved={onSaved} onCancel={() => onChange(false)} /> : (
        <Sheet verbs={[{ label: 'Change', run: () => onChange(true), testid: 'llm-change' }]}>
          {m.models.length > 1 && (
            <Pick label="Model" testid="llm-now-model" disabled={busy} value={m.value} onChange={(v) => void pick(v)}
              options={m.models.map((x) => ({ value: x.id, label: `${readable(x.id, names)}${x.id === m.recommended ? ' (recommended)' : ''}` }))} />
          )}
        </Sheet>
      )}
    </Row>
  )
}

type Way = 'plan' | 'key' | 'own'
const WAYS: Record<Way, string> = { plan: 'Your plan', key: 'API key', own: 'Your own server' }
const SAID: Record<Said['tone'], State> = { busy: 'running', ok: 'done', bad: 'failed' }
const APP: Record<string, string> = { planner_ai: 'Planning', priors_ai: 'Learning', research_ai: 'Research', intake_ai: 'Reading files' }

/** The connection, in place: one way at a time, each from kit parts; a button only once there is something to do. */
function Connect({ onSaved, onCancel }: { onSaved: (c: LlmSettings) => void; onCancel?: () => void }) {
  const c = useConnect({ onSaved })
  const [routes, setRoutes] = useState(false)
  const way: Way = c.onPlan ? 'plan' : c.own ? 'own' : 'key'
  const choose = (v: string) => {
    if (v === way) return
    if ((v === 'own') !== c.own) c.toggleOwn()
    c.setWay(v === 'plan' ? 'plan' : 'key')
  }
  const ways = [...(c.order.length ? ['plan'] : []), 'key', 'own'] as Way[]
  const said = c.said && <Row state={SAID[c.said.tone]} title={<span data-testid="key-said">{c.said.text}</span>} facts={[way === 'key' ? c.tile?.name : null]} />
  // a plan is used by its own row's verb; the way out of it is closing this row
  const verbs: Verb[] = [
    ...(way !== 'plan' && (c.canSave || c.saving) ? [{ label: 'Save', run: () => void c.save(), busy: c.saving, testid: 'llm-save' }] : []),
    ...(onCancel ? [{ label: 'Cancel', run: onCancel, testid: 'llm-cancel' }] : []),
  ]
  if (!c.providers) return null
  const connected = !!c.cfg && c.cfg.provider !== 'fake'

  const plans = way === 'plan' && c.tiles.map(({ p, r }) => (
    <PlanLine key={r.key} name={p.name} mark={p} r={r} here={c.here} inUse={c.cfg?.provider === 'cli' && c.cfg.cli === r.key} onUse={c.pickPlan} onLogIn={c.logIn} />
  ))

  const markLogIn = c.markRow && c.here && !busyRow(c.markRow)
  const key = way === 'key' && (
    <>
      <Field label="API key" type="password" value={c.key} onChange={c.typeKey} testid="llm-key"
        placeholder={c.storedHere ? 'Key stored' : 'Paste your API key'} />
      {said}
      {c.tile && (c.answer || c.storedHere) && (
        c.answer && !c.answer.models.length && !c.model
          ? <Field label="Model" value={c.model} onChange={c.setModel} placeholder="Model name" testid="llm-model" />
          : <Pick label="Model" testid="llm-model" disabled={c.busy} value={c.model || null} onChange={c.setModel}
              options={(c.answer?.models.length ? c.answer.models : [{ id: c.model }]).map((x) => ({ value: x.id, label: `${'name' in x && x.name ? x.name : readable(x.id)}${x.id === c.answer?.recommended ? ' (recommended)' : ''}` }))} />
      )}
      {!c.pasted && !c.tile && c.keyTiles.length > 0 && (
        <>
          <Pick label="No key yet" testid="key-get" value={c.mark} onChange={(v) => c.setMark(v)}
            options={c.keyTiles.map((x) => ({ value: x.key, label: x.name }))} />
          {c.markTile && (markLogIn || c.markTile.key_url) && (
            <span>
              {markLogIn && <Button onClick={() => void c.logIn(c.markTile!.cli!.key)} testid={`plan-login-${c.markTile.cli!.key}`}>Log in</Button>}
              {c.markTile.key_url && <Button onClick={() => window.open(c.markTile!.key_url, '_blank', 'noopener,noreferrer')} testid="key-get-link">Get a key</Button>}
            </span>
          )}
        </>
      )}
    </>
  )

  const own = way === 'own' && c.p && (
    <>
      <Pick label="Server" testid="provider" value={c.sel} onChange={(v) => { const x = c.providers?.find((y) => y.key === v); if (x) c.pickOwn(x) }}
        options={(c.providers ?? []).filter((x) => (x.kind === 'custom' || x.kind === 'local') && (!x.local || c.localAllowed || x.key === c.sel)).map((x) => ({ value: x.key, label: x.name }))} />
      <Field label="Address" value={c.base} onChange={c.setBase} placeholder={c.p.placeholder || 'https://host/v1'} testid="llm-base-url" />
      {c.p.local && !c.localAllowed && <Row mark="lock" tone="amber" title="This server refuses local models" />}
      {c.found.length > 0 && c.found.length <= PICK_MAX
        ? <Pick label="Model" testid="llm-model" value={c.model || null} onChange={c.setModel} options={c.found} />
        : <Field label="Model" value={c.model} onChange={c.setModel} placeholder={c.p.models[0] ?? 'Model name'} testid="llm-model" />}
      {c.p.needs_key && <Field label="Key" type="password" value={c.key} onChange={c.typeKey} placeholder={c.storedKey ? 'Key stored' : 'If it needs one'} testid="llm-key" />}
      {said}
    </>
  )

  // routes and the way back to the built-in model, once a model is connected
  const quiet = way !== 'plan' && connected && (
    <Row mark="sliders" title="Per task" facts={[Object.values(c.apps).some(Boolean) ? 'Routed' : 'One model for all']} open={routes} onOpen={() => setRoutes((o) => !o)} testid="llm-routing">
      <Sheet verbs={[{ label: 'Use the built-in model', run: () => void c.useBuiltIn(), busy: c.saving }]}>
        {KNOWN_APPS.map((a) => (
          <Field key={a} label={APP[a] ?? a} value={c.routing[a] ?? ''} placeholder={c.cfg?.default_model || 'Default'}
            onChange={(v) => c.setApps({ ...c.routing, [a]: v })} />
        ))}
      </Sheet>
    </Row>
  )

  return (
    <Sheet
      show={<>
        {ways.length > 1 && <Pick testid="way" value={way} onChange={choose} options={ways.map((w) => ({ value: w, label: WAYS[w] }))} />}
        {plans}{key}{own}{quiet}
      </>}
      text={way === 'plan' && !c.here && c.tiles.some(({ r }) => r.state !== 'signed_in') ? 'Log in from the computer it runs on.' : null}
      verbs={verbs}
    />
  )
}

/** One plan: its mark and name, the plan the client reports, where it stands, one verb. */
function PlanLine({ name, mark, r, here, inUse, onUse, onLogIn }: {
  name: string; mark: MarkOf; r: PlanRow; here: boolean; inUse: boolean
  onUse: (r: PlanRow) => void; onLogIn: (key: string) => void
}) {
  const busy = busyRow(r)
  const after = AFTER[r.state]
  const state: State = busy ? 'running' : after ? 'failed' : 'idle'
  const facts = r.state === 'signed_in' ? [r.plan, inUse ? 'In use' : 'Signed in']
    : busy ? [WORKING[r.state]] : after ? [after] : r.state === 'cannot_set_up' ? ["Can't be set up here"] : ['Not signed in']
  const verb: Verb | undefined = r.state === 'signed_in' ? (inUse ? undefined : { label: 'Use', run: () => onUse(r), testid: `plan-use-${r.key}` })
    : r.state === 'signing_in' && r.link && here ? { label: 'Open sign-in', run: () => window.open(r.link!, '_blank', 'noopener,noreferrer'), testid: `plan-open-${r.key}` }
    : busy || r.state === 'cannot_set_up' || !here ? undefined
    : { label: after ? 'Try again' : 'Log in', run: () => onLogIn(r.key), testid: `plan-login-${r.key}` }
  return (
    <Row mark={<ProviderMark p={mark} off={r.state !== 'signed_in'} />} state={state} title={name} facts={facts} verb={verb}
      testid={`plan-${r.key}`} attrs={{ 'data-state': r.state }} />
  )
}

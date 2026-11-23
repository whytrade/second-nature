// The model: how it is connected (useConnect) and what is connected (useModels); drawn from the
// kit by settings/Model.tsx, the one connection on Settings and on Home. The connection has
// three ways in. Your plan: Log in, and the server runs the vendor's own sign-in on its machine
// and checks the result itself. An API key: paste it; the server says whose it is (by its
// shape, or by asking that provider), lists what it can use and picks the model; one tiny call
// then checks it. A server of your own (any OpenAI-compatible URL, or one on this machine).
// The plan way exists only when the server allows it; nothing that can't be used is drawn.
// Model names come only from live lists (the plan's client, the provider, the server).
import { useEffect, useMemo, useRef, useState } from 'react'
import { api, type LlmSettings } from '../../api/client'
import type { KeyAnswer, KeyProblem, LlmTest, PlanRow, PlanRows, PlanState, Provider } from '../../api/types'
import { useToast } from '../../lib/toast'
import { connectMark } from './connectMarks'
import { Glass } from '../../components/glass/Glass'

export const KNOWN_APPS = ['planner_ai', 'priors_ai', 'research_ai', 'intake_ai']
const norm = (u: string | null | undefined) => (u ?? '').trim().replace(/\/+$/, '').toLowerCase()

type Way = 'plan' | 'key'
type Model = { id: string; name?: string }

export const PICK_MAX = 40 // a longer list is typed into, with suggestions
const BUSY: PlanState[] = ['setting_up', 'signing_in', 'checking']
export const busyRow = (r: PlanRow | undefined) => !!r && BUSY.includes(r.state)
export const WORKING: Partial<Record<PlanState, string>> = { setting_up: 'Setting up…', signing_in: 'Waiting for sign-in…', checking: 'Checking…' }
export const AFTER: Partial<Record<PlanState, string>> = { not_answering: "Signed in, but it isn't answering yet", set_up_failed: "Setting up didn't finish" }
// While something is under way the page asks often; otherwise now and then (the
// server only reads each client's own local status, cached).
const POLL_BUSY = 1500
const POLL_IDLE = 10000
const byKey = (rows: PlanRow[]) => Object.fromEntries(rows.map((r) => [r.key, r]))
// Plans in the order most people have them; a service that sells keys, not a plan, comes last.
const COMMON = ['anthropic', 'openai', 'google', 'xai', 'openrouter']
const common = (k: string) => { const i = COMMON.indexOf(k); return i < 0 ? COMMON.length : i }

// A pasted key: asked about once typing stops; then one tiny call checks it.
const KEY_MIN = 8
const WAIT_KEY = 450
const WAIT_CHECK = 250
const WAIT_OWN = 900 // a URL and a model typed by hand
/** The key itself: spaces, quotes or a leading NAME_KEY= copied around it are not part of it. */
const cleanKey = (s: string) => s.trim().replace(/^export\s+/, '').replace(/^[A-Z][A-Z0-9_]*_(?:KEY|TOKEN)\s*[=:]\s*/, '')
  .replace(/^["']+|["']+$/g, '').trim()
/** One plain sentence for why a key or a call did not work. */
function say(p: KeyProblem | undefined, who: string, own: boolean, error?: string): string {
  switch (p) {
    case 'wrong_key': return `${who} didn't accept this key`
    case 'no_credit': return 'This account has no credit left'
    case 'busy': return `${who} is busy. Try again in a minute`
    case 'no_model': return own ? `${who} doesn't have this model` : "This key can't use this model"
    case 'down': return `${who} isn't answering. Try again soon`
    case 'unreachable': return `Can't reach ${who}`
    case 'unknown_key': return 'Not a key we know'
    case 'not_a_key': return "That doesn't look like a key"
    default: return error ? `It didn't work: ${error}` : "It didn't work"
  }
}
const errText = (e: unknown) => (e instanceof Error ? e.message : String(e))
/** A model's name for a person: the name its list gives, else a one-word alias capitalised, else its id. */
export const readable = (id: string, names?: Record<string, string>) => names?.[id] ?? (/^[a-z]+$/.test(id) ? id[0].toUpperCase() + id.slice(1) : id)
const onThisMachine = (u: string | null | undefined) => /^(localhost|127\.|\[::1\])/.test(hostOf(u ?? ''))

export type Said = { tone: 'ok' | 'bad' | 'busy'; text: string }
type Heard = { for: string; at?: KeyAnswer; error?: string }
type Checked = { for: string; at?: LlmTest; error?: string }
export type MarkOf = Pick<Provider, 'key' | 'kind'>

/** What is connected: whose it is (its mark and name), the plan the client reports (or
 *  "API key"), the model, and what there is to pick from (asked once per connection). */
export function useModels(cfg: LlmSettings) {
  const [providers, setProviders] = useState<Provider[] | null>(null)
  const [list, setList] = useState<{ for: string; models: Model[]; choices: string[]; recommended: string } | null>(null)
  useEffect(() => { api.providers().then((r) => setProviders(r.providers)).catch(() => setProviders([])) }, [])
  const plan = cfg.provider === 'cli'
  const tile = useMemo(() => (providers ?? []).find((x) => (plan ? x.cli?.key === cfg.cli : !!x.base_url && norm(x.base_url) === norm(cfg.base_url))), [providers, plan, cfg.cli, cfg.base_url])
  const keyed = !plan && !!tile?.key_url // a provider from the list, on its key
  const where = plan ? `cli:${cfg.cli}` : keyed ? `key:${tile!.key}` : `own:${cfg.base_url ?? ''}`
  // What there is to pick from: the plan's own list; the provider's list with the stored key;
  // what the server of your own lists.
  useEffect(() => {
    if (!providers || plan || list?.for === where) return
    let live = true
    const done = (r: { models: Model[]; choices: string[]; recommended: string }) => { if (live) setList({ for: where, ...r }) }
    if (keyed) api.llmKey({ provider: where.slice(4) }).then(done).catch(() => {})
    else if (cfg.base_url) api.llmModels({ base_url: cfg.base_url }).then((r) => done({ models: r.models.map((id) => ({ id })), choices: [], recommended: '' })).catch(() => {})
    return () => { live = false }
  }, [providers, plan, keyed, where, cfg.base_url, list?.for])
  const row = plan ? tile?.cli : undefined
  const value = cfg.default_model || row?.models[0] || ''
  const models: Model[] = plan ? [...new Set([...(row?.models ?? []), ...(value ? [value] : [])])].map((id) => ({ id }))
    : list?.for === where ? list.models : value ? [{ id: value }] : []
  const name = tile?.name ?? (plan ? 'Your plan' : hostOf(cfg.base_url) || 'Your server')
  const tier = plan ? row?.plan : keyed ? 'API key' : undefined
  const mark: MarkOf = tile ?? { key: onThisMachine(cfg.base_url) ? 'local' : 'custom', kind: onThisMachine(cfg.base_url) ? 'local' : 'custom' }
  const listed = list?.for === where ? list : null
  return { tile, name, tier, mark, value, models, choices: listed?.choices, recommended: listed?.recommended }
}

/** How the model gets connected: the plans (polled), a pasted key (asked about, then checked),
 *  a server of your own, the per-app routes. A signed-in plan is used the moment it is chosen. */
export function useConnect({ onSaved }: { onSaved?: (cfg: LlmSettings) => void }) {
  const toast = useToast()
  const [providers, setProviders] = useState<Provider[] | null>(null)
  const [localAllowed, setLocalAllowed] = useState(true)
  const [cfg, setCfg] = useState<LlmSettings | null>(null)
  const [way, setWay] = useState<Way>('key')
  // Your plan: one row per client, polled; `plan` = the one chosen.
  const [rows, setRows] = useState<Record<string, PlanRow>>({})
  const [here, setHere] = useState(false)
  const [plan, setPlan] = useState<string | null>(null)
  const [order, setOrder] = useState<string[]>([])
  const pressed = useRef<string | null>(null) // Log in pressed on this page, for this client
  // An API key: whose it is (`prov`, recognised or saved) and its model; or a server of your
  // own (`own`: `sel` = custom | local, a URL and a typed model).
  const [prov, setProv] = useState<string | null>(null)
  const [own, setOwn] = useState(false)
  const [sel, setSel] = useState<string | null>(null)
  const [mark, setMark] = useState<string | null>(null) // no key yet: whose key to get
  const markRef = useRef<string | null>(null)
  useEffect(() => { markRef.current = mark }, [mark])
  const [base, setBase] = useState('')
  const [model, setModel] = useState('')
  const [key, setKey] = useState('')
  const [heard, setHeard] = useState<Heard | null>(null)
  const [checked, setChecked] = useState<Checked | null>(null)
  const [apps, setApps] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)
  const busy = saving

  useEffect(() => {
    let live = true
    Promise.all([api.providers(), api.llm().catch(() => null)]).then(([p, c]) => {
      if (!live) return
      setProviders(p.providers)
      setLocalAllowed(p.local_allowed)
      setHere(!!p.plan_here)
      setCfg(c)
      if (c) setApps(c.apps ?? {})
      const all = p.providers.flatMap((x) => (x.cli ? [x.cli] : []))
      // a sign-in that hands back a key is a way to get a key: it lives under API key
      const found = p.providers.flatMap((x) => (x.cli && !x.sign_in ? [x.cli] : []))
      setRows(byKey(all))
      // signed in first, then as listed; fixed from here on so rows never jump while they change
      const rank = (r: PlanRow) => (r.state === 'signed_in' ? 0 : 100) + common(p.providers.find((x) => x.cli?.key === r.key)?.key ?? '')
      setOrder([...found].sort((a, b) => rank(a) - rank(b)).map((r) => r.key))
      const ready = found.find((r) => r.state === 'signed_in')
      if (c?.provider === 'cli' && c.cli && found.some((r) => r.key === c.cli)) {
        setWay('plan'); setPlan(c.cli)
      } else if (c && c.provider !== 'fake' && c.base_url) {
        // saved on a provider from the list: that provider, its model, its key stored;
        // anywhere else: the server-of-your-own form, as it was filled in
        const hit = p.providers.find((x) => x.base_url && norm(x.base_url) === norm(c.base_url))
        if (hit?.key_url) setProv(hit.key)
        else { setOwn(true); setSel(hit?.key ?? 'custom'); setBase(c.base_url) }
        setModel(c.default_model ?? '')
      } else if (found.length && (p.plan_here || ready)) {
        setWay('plan'); setPlan(ready?.key ?? null)
      }
    }).catch(toast.error)
    return () => { live = false }
  }, [toast.error])

  const onPlan = way === 'plan' && order.length > 0

  // A new answer about the plans. When the Log in pressed here has finished signed in,
  // that plan is the one chosen (the server saved it): show what is saved now.
  const apply = (r: PlanRows) => {
    setHere(r.here)
    setRows(byKey(r.plans))
    const mine = pressed.current
    const row = mine ? r.plans.find((x) => x.key === mine) : undefined
    if (!mine || !row || busyRow(row)) return
    pressed.current = null
    if (row.state !== 'signed_in') return
    setPlan(mine)
    api.llm().then((c) => { setCfg(c); onSaved?.(c) }).catch(() => {})
  }
  const applyRef = useRef(apply)
  useEffect(() => { applyRef.current = apply })

  // Poll (never stream): often while something is under way, now and then otherwise.
  const anyBusy = Object.values(rows).some(busyRow)
  useEffect(() => {
    if (!onPlan) return
    const t = window.setTimeout(() => {
      api.plans().then((r) => applyRef.current(r)).catch(() => setRows((x) => ({ ...x })))
    }, anyBusy ? POLL_BUSY : POLL_IDLE)
    return () => window.clearTimeout(t)
  }, [onPlan, rows, anyBusy])

  const logIn = async (k: string) => {
    pressed.current = k
    try {
      const r = await api.planLogin(k)
      // a sign-in for apps: the provider's own page, which sends the browser back here
      if (r.go?.startsWith('https://')) { window.location.assign(r.go); return }
      apply(r)
    } catch (e) { pressed.current = null; toast.error(e) }
  }

  // ── an API key ──
  // The providers a key can be from (each has a page to get one), in the order most people have them.
  const keyTiles = useMemo(() => (providers ?? []).filter((x) => !!x.key_url && !!x.base_url && !x.plan_only)
    .sort((a, b) => common(a.key) - common(b.key)), [providers])
  const savedTile = cfg && cfg.provider === 'openai_compat' ? keyTiles.find((x) => norm(x.base_url) === norm(cfg.base_url)) : undefined
  const tile = prov ? keyTiles.find((x) => x.key === prov) : undefined
  const pasted = cleanKey(key)
  const storedHere = !pasted && !!savedTile && savedTile.key === prov && !!cfg?.key_set
  // What to ask the server about: the pasted key, or (nothing pasted) the saved provider's list.
  const want = onPlan || own ? '' : pasted.length >= KEY_MIN ? `key:${pasted}` : savedTile && prov === savedTile.key ? `stored:${prov}` : ''
  useEffect(() => {
    if (!want) { setHeard(null); return }
    let live = true
    const pastedKey = want.startsWith('key:') ? want.slice(4) : ''
    setHeard({ for: want })
    const t = window.setTimeout(() => {
      api.llmKey(pastedKey ? { api_key: pastedKey, provider: markRef.current ?? undefined } : { provider: want.slice(7) }).then((r) => {
        if (!live) return
        setHeard({ for: want, at: r })
        if (pastedKey) { setProv(r.provider); setModel(r.recommended) } else setModel((m) => m || r.recommended)
      }).catch((e) => { if (live) setHeard({ for: want, error: errText(e) }) })
    }, pastedKey ? WAIT_KEY : 0)
    return () => { live = false; window.clearTimeout(t) }
  }, [want])
  const answer = heard?.for === want ? heard.at : undefined
  const typeKey = (v: string) => {
    setKey(v)
    if (own) return
    // a new key decides whose it is; none: back to what is saved
    if (cleanKey(v)) { setProv(null); setModel('') } else { setProv(savedTile?.key ?? null); setModel(savedTile ? cfg?.default_model ?? '' : '') }
  }

  // ── a server of your own: what it lists, so a model can be picked (a typed one still works) ──
  const [listed, setListed] = useState<{ base: string; models: string[] }>({ base: '', models: [] })
  const listFor = !onPlan && own && sel ? base.trim() : ''
  const found = listFor && listed.base === listFor ? listed.models : []
  useEffect(() => {
    if (!listFor) return
    let live = true
    const t = window.setTimeout(() => {
      api.llmModels({ base_url: listFor, api_key: cleanKey(key) || undefined }).then((r) => {
        if (!live) return
        setListed({ base: listFor, models: r.models })
        if (r.models.length === 1) setModel((m) => (m.trim() ? m : r.models[0]))
      }).catch(() => { if (live) setListed({ base: listFor, models: [] }) })
    }, 450)
    return () => { live = false; window.clearTimeout(t) }
  }, [listFor, key])
  const p = useMemo(() => (own ? providers?.find((x) => x.key === sel) ?? null : null), [providers, sel, own])
  const sameEndpoint = !!cfg && cfg.provider !== 'fake' && norm(cfg.base_url) === norm(base)
  const storedKey = sameEndpoint && !!cfg?.key_set

  // ── it checks itself: one tiny call once a key and a model are in (never on a page just opened) ──
  const probe = (() => {
    if (onPlan) return ''
    if (own) {
      const b = base.trim(); const m = model.trim(); const k = cleanKey(key)
      if (!b || !m || (sameEndpoint && m === (cfg?.default_model ?? '') && !k)) return ''
      return JSON.stringify({ base_url: b, model: m, api_key: k || undefined })
    }
    if (!tile || !model.trim() || !answer || answer.problem) return ''
    if (!pasted && model.trim() === (cfg?.default_model ?? '')) return ''
    return JSON.stringify({ base_url: tile.base_url, model: model.trim(), api_key: pasted || undefined })
  })()
  useEffect(() => {
    if (!probe) { setChecked(null); return }
    let live = true
    setChecked({ for: probe })
    const t = window.setTimeout(() => {
      api.llmTest(JSON.parse(probe)).then((r) => { if (live) setChecked({ for: probe, at: r }) })
        .catch((e) => { if (live) setChecked({ for: probe, error: errText(e) }) })
    }, own ? WAIT_OWN : WAIT_CHECK)
    return () => { live = false; window.clearTimeout(t) }
  }, [probe, own])
  const check = checked?.for === probe ? checked : null
  const who = own ? hostOf(base) || 'the server' : tile?.name ?? 'the provider'
  const fromCheck = (): Said | null => {
    if (!check) return null
    if (!check.at && !check.error) return { tone: 'busy', text: 'Checking…' }
    if (check.error) return { tone: 'bad', text: check.error }
    return check.at!.ok ? { tone: 'ok', text: own ? 'It answers' : 'This key works' }
      : { tone: 'bad', text: say(check.at!.reason, who, own, check.at!.error) }
  }
  const said: Said | null = own ? fromCheck() : !heard || heard.for !== want || want.startsWith('stored:') && !heard.at?.problem ? fromCheck()
    : heard.error ? { tone: 'bad', text: heard.error }
    : !heard.at ? { tone: 'busy', text: 'Checking…' }
    : heard.at.problem ? { tone: 'bad', text: say(heard.at.problem, who, false) }
    : fromCheck()

  const tiles = useMemo(() => {
    const byProvider = Object.fromEntries((providers ?? []).map((x) => [x.cli?.key ?? '', x]))
    return order.flatMap((k) => (byProvider[k] && rows[k] ? [{ p: byProvider[k], r: rows[k] }] : []))
  }, [providers, order, rows])
  // A row signed in through the provider's sign-in for apps: a stored key, not a client here.
  const keyTile = (k: string | null) => (k ? providers?.find((x) => x.sign_in && x.cli?.key === k) : undefined)
  const chosen = plan ? rows[plan] : undefined
  const planReady = chosen?.state === 'signed_in'
  const keyReady = !!tile && !!model.trim() && (!!pasted || storedHere)
  const ownReady = !!base.trim() && !!model.trim()
  const canSave = !busy && (onPlan ? planReady : own ? ownReady : keyReady)
  const markTile = mark ? keyTiles.find((x) => x.key === mark) : undefined
  const markRow = markTile?.sign_in && markTile.cli ? rows[markTile.cli.key] : undefined

  const pickOwn = (x: Provider) => {
    setSel(x.key)
    setBase(x.base_url)
    if (!x.models.includes(model)) setModel('')
  }
  const toggleOwn = () => {
    const next = !own
    setOwn(next)
    setKey('') // a key typed for one way never carries into the other (nor gets asked about)
    if (next && !sel) pickOwn(providers?.find((x) => x.key === 'custom') ?? ({ key: 'custom', base_url: '', models: [] } as unknown as Provider))
    if (!next) { setProv(savedTile?.key ?? null); setModel(savedTile ? cfg?.default_model ?? '' : '') }
  }
  // Settings: choosing a signed-in plan uses it (its strongest model); setup chooses on Continue.
  const putPlan = async (k: string, m: string) => {
    setSaving(true)
    try {
      const r = await api.putLlm({ provider: 'cli', cli: k, default_model: m })
      setCfg(r); onSaved?.(r)
      toast.show('Saved')
    } catch (err) { toast.error(err) } finally { setSaving(false) }
  }
  const pickPlan = (r: PlanRow) => {
    setPlan(r.key)
    if (!keyTile(r.key) && !(cfg?.provider === 'cli' && cfg.cli === r.key)) void putPlan(r.key, r.models[0] ?? '')
  }
  // a plan is used by its own row's verb; this saves a key or a server of your own
  const save = async () => {
    if (!canSave || onPlan) return
    const v = own ? { base_url: base.trim(), model: model.trim(), api_key: cleanKey(key) }
      : { base_url: tile!.base_url, model: model.trim(), api_key: pasted }
    setSaving(true)
    try {
      const routes = Object.fromEntries(Object.entries(apps).filter(([, m]) => m))
      const body: Record<string, unknown> = { provider: 'openai_compat', base_url: v.base_url, default_model: v.model, apps: routes }
      if (v.api_key) body.api_key = v.api_key
      const r = await api.putLlm(body)
      setCfg(r); setKey(''); onSaved?.(r)
      toast.show('Saved')
    } catch (err) { toast.error(err) } finally { setSaving(false) }
  }
  const useBuiltIn = async () => {
    setSaving(true)
    try {
      const r = await api.putLlm({ provider: 'fake', base_url: '', default_model: '' })
      setCfg(r); onSaved?.(r); setSel(null); setProv(null); setOwn(false); setPlan(null); setBase(''); setModel(''); setKey('')
      toast.show('Built-in model')
    } catch (err) { toast.error(err) } finally { setSaving(false) }
  }

  const routing: Record<string, string> = { ...Object.fromEntries(KNOWN_APPS.map((a) => [a, ''])), ...apps }

  return {
    providers, localAllowed, cfg, setWay, rows, here, plan, order, onPlan, logIn, pickPlan, putPlan,
    keyTiles, tile, pasted, storedHere, answer, key, typeKey, model, setModel, mark, setMark, markTile, markRow,
    own, toggleOwn, sel, pickOwn, base, setBase, p, found, storedKey, said, tiles, keyTile,
    canSave, save, saving, busy, useBuiltIn, apps, setApps, routing,
  }
}

// Each mark has its own colour (an oklch hue), so the row can be told apart at a glance.
// (One provider's own mark is black and white, so it has no hue: it stays neutral glass.)
const MARK_HUE: Record<string, number | null> = { openai: null, xai: null, anthropic: 48, google: 262, openrouter: 292, custom: 82, local: 205, aggregator: 320, lab: 232 }

/** The provider's mark, in glass on its own shape, at `size` (the kit's rows draw it at 18). Grey when it cannot be used yet. */
export function ProviderMark({ p, off, size = 18 }: { p: MarkOf; off?: boolean; size?: number }) {
  const hue = p.key in MARK_HUE ? MARK_HUE[p.key] : (MARK_HUE[p.kind] ?? 262)
  return <Glass icon={connectMark(p.key, p.kind)} tone={off || hue == null ? 'graphite' : 'hue'} hue={hue ?? undefined} size={size} />
}

function hostOf(u: string | null) { try { return u ? new URL(u).host : '' } catch { return u ?? '' } }

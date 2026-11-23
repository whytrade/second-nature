// A link from "Another device" or "Invite someone", opened on another computer (signed out or
// not). The link is the permission: nobody has to do anything on the computer that made it.
// One primary action for each case: a computer that can have the app gets its one download,
// already tied, so it is in when it first opens (or continues in the browser); a phone, or a
// computer with no app here, continues in the browser; someone invited gives their name and
// joins. A used link and a dead link each say so. The code rides after '#' and goes to the
// server in a body only.
import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { api, ApiError } from '../api/client'
import type { AppBuildKind, DeviceKind, GetInfo, GetState } from '../api/types'
import { useSession } from '../lib/session'
import { useToast } from '../lib/toast'
import { Field, Page, Row, Section, Sheet } from '../kit'

const FAST = 600 // after Download, while the page is visible: did it go?
const STUCK = 5000 // nothing came down by then: offer it again

type Step = 'ready' | 'taken' | 'landed'

/** What this computer is: the server's reading of the browser, except an iPad that says Mac. */
function thisKind(info: GetInfo): AppBuildKind | '' {
  if (info.mine === 'mac' && navigator.maxTouchPoints > 1) return ''
  return info.mine
}

/** What this device is, for a browser sign-in (no browser or maker names). */
function deviceKind(): DeviceKind {
  if (!window.matchMedia?.('(pointer: coarse)').matches) return 'computer'
  return Math.min(window.screen.width, window.screen.height, window.innerWidth || Infinity) < 600 ? 'phone' : 'tablet'
}

/** The download, started by the page itself (the file's name carries the tie), in a frame
 *  no one sees: a refusal lands there, never in place of this page. */
function fetchApp() {
  const f = document.createElement('iframe')
  f.hidden = true
  f.src = api.getDownload
  document.body.appendChild(f)
  window.setTimeout(() => f.remove(), 60_000)
}

export default function Get() {
  const { hash } = useLocation()
  const nav = useNavigate()
  const toast = useToast()
  const { reload } = useSession()
  const code = decodeURIComponent(hash.slice(1)).trim()
  // undefined = reading the link; null = it does not work (`why` says how)
  const [info, setInfo] = useState<GetInfo | null | undefined>(undefined)
  const [why, setWhy] = useState<string | null>(null)
  const [step, setStep] = useState<Step>('ready')
  const [got, setGot] = useState<AppBuildKind | null>(null)
  const [stuck, setStuck] = useState(false)
  const [busy, setBusy] = useState(false)

  const follow = useCallback((s: GetState | null) => {
    if (!s || s.state === 'none') return
    setGot(s.got)
    setStep((x) => (s.state === 'taken' && x !== 'landed' ? 'taken' : 'landed'))
  }, [])

  useEffect(() => {
    let live = true
    if (!code) { setInfo(null); return }
    api.getPeek(code)
      .then((i) => { if (!live) return; setInfo(i); follow(i.taken) })
      .catch((e) => { if (!live) return; setInfo(null); if (e instanceof ApiError && (e.status === 410 || e.status === 429)) setWhy(e.message) })
    return () => { live = false }
  }, [code, follow])

  // After Download, while this page is visible: did the app go?
  useEffect(() => {
    if (step !== 'taken') return
    let on = true, t = 0
    const look = async () => {
      if (!on) return
      if (!document.hidden) {
        try { const s = await api.getState(); if (on) follow(s) } catch { /* the next look */ }
      }
      t = window.setTimeout(look, FAST)
    }
    t = window.setTimeout(look, FAST)
    const late = window.setTimeout(() => setStuck(true), STUCK)
    return () => { on = false; window.clearTimeout(t); window.clearTimeout(late) }
  }, [step, follow])

  const take = async (kind: AppBuildKind | null, name: string) => {
    setBusy(true)
    try {
      const r = await api.getTake(code, kind ?? deviceKind(), name)
      if (kind) { setGot(kind); setStep('taken'); fetchApp() }
      else if ('user' in r) { await reload(); nav('/', { replace: true }) }
    } catch (e) {
      if (e instanceof ApiError && (e.status === 400 || e.status === 410)) { setInfo(null); setWhy(e.status === 410 ? e.message : null) }
      else toast.error(e)
    } finally { setBusy(false) }
  }

  return (
    <Page one title={info === undefined ? undefined : info?.workspace ?? 'second-self'} testid="get">
      {info === undefined ? <div aria-busy="true" />
        : info === null ? <Section title={why ?? 'This link no longer works'} testid="get-gone" />
          : step === 'ready' ? <Choose info={info} busy={busy} onTake={(k, n) => void take(k, n)} />
            : <Done info={info} landed={step === 'landed'} got={got} stuck={stuck} onFetch={() => { fetchApp(); setStuck(false) }} />}
    </Page>
  )
}

/** One thing to do for each case. A computer that can have the app: its one download
 *  (already tied), or Continue in the browser. A phone, a tablet, a computer with no app here:
 *  Continue. Someone invited: their name, then Join (in the browser). */
function Choose({ info, busy, onTake }: { info: GetInfo; busy: boolean; onTake: (kind: AppBuildKind | null, name: string) => void }) {
  const someone = info.for_whom === 'someone'
  const kind = thisKind(info)
  const main = someone ? undefined : info.builds.find((b) => b.kind === kind)
  const [name, setName] = useState('')
  const first = useRef<HTMLInputElement>(null)
  useEffect(() => { first.current?.focus() }, [])
  const ready = !busy && (!someone || name.trim().length > 0)
  const go = (k: AppBuildKind | null) => { if (ready) onTake(k, name.trim()) }
  if (someone) {
    return (
      <Section title="Join" mark="person" tone="accent" testid="get-choose">
        <Sheet verbs={[{ label: 'Join', run: () => go(null), disabled: !ready, busy, testid: 'get-continue' }]}>
          <Field label="Your name" value={name} onChange={setName} onEnter={() => go(null)} inputRef={first} testid="get-name" />
        </Sheet>
      </Section>
    )
  }
  if (main) {
    return (
      <Section title={`The app for this ${main.label}`} mark="download" tone="accent" testid="get-choose">
        <Sheet verbs={[
          { label: 'Download', run: () => go(main.kind), disabled: !ready, busy, testid: 'get-download' },
          { label: 'Continue in the browser', run: () => go(null), disabled: !ready, testid: 'get-continue' },
        ]} />
      </Section>
    )
  }
  const here = deviceKind()
  return (
    <Section title={`Sign in on this ${here}`} mark={here === 'computer' ? 'laptop' : undefined} tone="accent" testid="get-choose">
      <Sheet verbs={[{ label: 'Continue', run: () => go(null), disabled: !ready, busy, testid: 'get-continue' }]} />
    </Section>
  )
}

/** Downloaded: the one thing left to do (on Windows, past its warning too). */
function Done({ info, landed, got, stuck, onFetch }: { info: GetInfo; landed: boolean; got: AppBuildKind | null; stuck: boolean; onFetch: () => void }) {
  const label = info.builds.find((b) => b.kind === got)?.label ?? 'The app'
  return (
    <Section title={landed ? 'Open what downloaded' : 'Downloading'} mark="download" tone="accent" testid="get-done-section">
      <Row state={landed ? 'done' : 'running'} title={label} testid="get-done"
        facts={[landed && got === 'windows' ? <span data-testid="get-windows">If Windows warns: More info, then Run anyway</span> : null]}
        verb={landed || stuck ? { label: 'Download again', run: onFetch, testid: 'get-fetch' } : undefined} />
    </Section>
  )
}

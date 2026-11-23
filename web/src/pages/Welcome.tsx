// The way in, signed out on this device: the workspaces on this computer (each one to
// open), and a new one (a name, a workspace name, and an email only when sign-in needs
// one). After the name the person is in the workspace, on Home; nothing typed here
// becomes an action. Another device with no link: open the link you were sent, or ask a
// signed-in screen to let it in (DeviceAsk).
import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import type { AuthMode, HereWorkspace } from '../api/types'
import { useSession } from '../lib/session'
import { useToast } from '../lib/toast'
import { copyText } from '../lib/clipboard'
import { appSignedOut, inApp } from '../lib/app'
import { DeviceAsk } from '../components/DeviceAsk'
import { Button, Field, Page, Pick, Row, Section, Sheet } from '../kit'

export default function Welcome() {
  const { me } = useSession()
  const nav = useNavigate()
  useEffect(() => { if (me) nav('/', { replace: true }) }, [me, nav])
  return <Page one title="second-self" testid="welcome">{!me && <SignIn />}</Page>
}

function SignIn() {
  const { reload } = useSession()
  const nav = useNavigate()
  const toast = useToast()
  const [mode, setMode] = useState<AuthMode | null>(null)
  const [asking, setAsking] = useState(false)
  const [fresh, setFresh] = useState(false) // a new workspace beside the ones already here: asked for
  const [sentTo, setSentTo] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let live = true
    api.authMode().then((m) => { if (live) setMode(m) })
      .catch(() => { if (live) setMode({ local_owner: false, this_machine: false, mail: false }) })
    return () => { live = false }
  }, [])
  // Another device with no mail: asking a signed-in screen is the one way in (no form that pretends to send).
  const askOnly = !!mode && !mode.local_owner && !mode.this_machine && !mode.mail
  // The desktop app on the computer that runs it: this computer's own person is simply in,
  // in the workspace used last, unless they signed out here on purpose. Nowhere else:
  // `local_owner` is false for every other caller.
  const opening = !!mode?.local_owner && !!mode.workspaces?.length && inApp() && !appSignedOut.get()
  useEffect(() => {
    if (!opening || !mode?.workspaces?.length) return
    api.openWorkspace(mode.workspaces[0].id).then(() => reload()).catch((e) => toast.error(e))
  }, [opening]) // eslint-disable-line react-hooks/exhaustive-deps
  if (opening) return <div data-testid="onb-opening" aria-busy="true" />

  if (sentTo) {
    return (
      <Section title={mode?.mail ? 'Check your email' : 'Sign-in link printed'} testid="onb-sent"
        empty={mode?.mail ? `A sign-in link is on its way to ${sentTo}.` : 'It is in the window where the server runs.'}
        control={<Button onClick={() => setSentTo(null)}>Different email</Button>} />
    )
  }
  if (askOnly && !asking) {
    // Another device with no link: the way in is a link from a signed-in one; asking a
    // signed-in screen stays behind one quiet control, for when there is none.
    return <Section title="Open the link you were sent" testid="onb-link-first"
      control={<Button onClick={() => setAsking(true)} testid="onb-ask">Ask to come in</Button>} />
  }
  if (asking) {
    return (
      <div data-testid="onb-code">
        <DeviceAsk onIn={async () => { await reload() }} />
        {!askOnly && <Button onClick={() => setAsking(false)} testid="onb-by-email">Use email instead</Button>}
      </div>
    )
  }
  const open = async (id: string) => {
    setBusy(true)
    try { await api.openWorkspace(id); appSignedOut.set(false); await reload() } catch (e) { toast.error(e) } finally { setBusy(false) }
  }
  const make = async (name: string, workspace: string, email: string | null, network: boolean) => {
    setBusy(true)
    appSignedOut.set(false)
    try {
      const r = await api.signup(email ? { name, email, org_name: workspace } : { name, org_name: workspace })
      // In production signup only emails a sign-in link (no session yet).
      if (email && r && typeof r === 'object' && 'sent' in r && (r as { sent: unknown }).sent) { setSentTo(email); return }
      // In at once: the workspace is entered and the person lands on Home.
      await api.enter()
      if (network) await api.setReach('network')
      await reload()
      nav('/', { replace: true })
    } catch (e) { toast.error(e) } finally { setBusy(false) }
  }
  return (
    <>
      {!!mode?.workspaces?.length && <Here list={mode.workspaces} busy={busy} onOpen={open} onNew={fresh ? undefined : () => setFresh(true)} />}
      {(fresh || !mode?.workspaces?.length) && <Hello busy={busy} nameOnly={mode ? mode.local_owner : null} canPlace={!!mode?.can_place}
        onAsk={mode && !mode.local_owner ? () => setAsking(true) : undefined} onSubmit={make} />}
    </>
  )
}

/** The workspaces on this computer, each one to open (only its own person sees them). */
function Here({ list, busy, onOpen, onNew }: { list: HereWorkspace[]; busy: boolean; onOpen: (id: string) => void; onNew?: () => void }) {
  return (
    <Section title="On this computer" testid="onb-here" control={onNew && <Button onClick={onNew} testid="onb-new">New workspace</Button>}>
      {list.map((w) => (
        <Row key={w.id} mark="building" title={w.name} facts={[w.person]}
          verb={{ label: 'Open', run: () => onOpen(w.id), disabled: busy, testid: 'onb-open' }} />
      ))}
    </Section>
  )
}

/** `nameOnly`: this machine's own person starts with a name alone (the server decides;
 *  null = not known yet); a new name always makes a new workspace. Otherwise the email is
 *  the sign-in identity, and `onAsk` lets this device ask a signed-in one instead. */
const PLACES = [{ value: 'computer', label: 'Local' }, { value: 'network', label: 'LAN' }, { value: 'server', label: 'Remote' }]
/** What the person's own agent is told, to put it on a server (SETUP.md is written for it). */
const FOR_AGENT = 'In the second-nature folder, follow SETUP.md and set it up on a server for me.'

/** `canPlace`: at the computer it runs on, where it runs is chosen here too (a server is
 *  set up by the person's agent: one line to hand it). */
function Hello({ busy, nameOnly, canPlace, onAsk, onSubmit }: {
  busy: boolean; nameOnly: boolean | null; canPlace: boolean; onAsk?: () => void
  onSubmit: (name: string, workspace: string, email: string | null, network: boolean) => void
}) {
  const [place, setPlace] = useState('computer')
  const [copied, setCopied] = useState(false)
  const [name, setName] = useState('')
  const [workspace, setWorkspace] = useState('')
  const [email, setEmail] = useState('')
  const first = useRef<HTMLInputElement>(null)
  useEffect(() => { first.current?.focus() }, [])
  const ok = !!(name.trim() && workspace.trim() && nameOnly !== null && (nameOnly || /.+@.+\..+/.test(email)))
  const submit = () => { if (ok && !busy) onSubmit(name.trim(), workspace.trim(), nameOnly ? null : email.trim(), place === 'network') }
  const server = canPlace && place === 'server'
  return (
    <Section title="New workspace" testid="onb-hello"
      control={onAsk && <Button onClick={onAsk} testid="onb-have-code">Ask a signed-in device</Button>}>
      <Sheet verbs={[server
        ? { label: copied ? 'Copied' : 'Copy for your agent', run: () => setCopied(copyText(FOR_AGENT)), testid: 'onb-server' }
        : { label: 'Continue', run: submit, disabled: !ok, busy, testid: 'onb-next' }]}>
        {canPlace && <Pick options={PLACES} value={place} onChange={setPlace} testid="onb-place" />}
        {!server && <><Field label="Your name" value={name} onChange={setName} onEnter={submit} inputRef={first} testid="onb-name" />
        <Field label="Workspace name" value={workspace} onChange={setWorkspace} onEnter={submit} testid="onb-workspace" />
        {nameOnly === false && <Field label="Email" value={email} onChange={setEmail} onEnter={submit} testid="onb-email" />}</>}
      </Sheet>
    </Section>
  )
}

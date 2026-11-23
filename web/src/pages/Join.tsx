// A join link, opened: an invited person gives a name (and an email only where sign-in needs
// one) and becomes a member; a device link signs its own account in here. Opening the page
// reads the link; only the button uses it. `/join` with no link: the way in is a link from a
// signed-in screen; asking one to let this device in is the quiet fallback. Already signed in
// here: nothing to sign in again.
import { useEffect, useRef, useState } from 'react'
import { Navigate, useNavigate, useParams } from 'react-router-dom'
import { api } from '../api/client'
import type { JoinInfo } from '../api/types'
import { useSession } from '../lib/session'
import { useToast } from '../lib/toast'
import { DeviceAsk } from '../components/DeviceAsk'
import { Button, Field, Page, Section, Sheet } from '../kit'

export default function Join() {
  const { token = '' } = useParams()
  const { me } = useSession()
  if (me && !token) return <Navigate to="/" replace />
  return token ? <JoinLink token={token} /> : <Page one title="second-self" testid="join"><NoLink /></Page>
}

/** Signed out, no link: open the link you were sent; or ask a signed-in screen. */
function NoLink() {
  const { reload } = useSession()
  const nav = useNavigate()
  const [asking, setAsking] = useState(false)
  if (asking) return <DeviceAsk onIn={async () => { await reload(); nav('/', { replace: true }) }} />
  return <Section title="Open the link you were sent" testid="join-no-link"
    control={<Button onClick={() => setAsking(true)} testid="join-ask">Ask to come in</Button>} />
}

function JoinLink({ token }: { token: string }) {
  const { me, reload } = useSession()
  const nav = useNavigate()
  const toast = useToast()
  // undefined = reading the link; null = it no longer works
  const [info, setInfo] = useState<JoinInfo | null | undefined>(undefined)
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [busy, setBusy] = useState(false)
  const [sentTo, setSentTo] = useState<string | null>(null)
  const first = useRef<HTMLInputElement>(null)

  useEffect(() => {
    let live = true
    api.joinInfo(token).then((i) => { if (live) setInfo(i) }).catch(() => { if (live) setInfo(null) })
    return () => { live = false }
  }, [token])
  useEffect(() => { first.current?.focus() }, [info])

  const invite = info?.kind === 'invite'
  const ok = !!info && (!invite || (!!name.trim() && (!info.needs_email || /.+@.+\..+/.test(email))))
  const submit = async () => {
    if (!info || !ok || busy) return
    setBusy(true)
    try {
      const r = await api.join(token, invite ? { name: name.trim(), ...(info.needs_email ? { email: email.trim() } : {}) } : {})
      if ('sent' in r) { setSentTo(email.trim()); return }
      await reload()
      nav('/', { replace: true })
    } catch (err) {
      toast.error(err)
      // a link that stopped working says so in place of the form
      api.joinInfo(token).catch(() => setInfo(null))
    } finally { setBusy(false) }
  }

  // a device link opened where this account is already signed in: nothing to sign in again
  if (info && me && !invite) return <Navigate to="/" replace />
  return (
    <Page one title={info === undefined ? undefined : info?.workspace ?? 'second-self'} testid="join">
      {info === undefined ? <div aria-busy="true" />
        : info === null ? <Section title="This link no longer works" testid="join-gone" />
          : sentTo ? <Section title="Check your email" empty={`A sign-in link is on its way to ${sentTo}.`} testid="join-sent" />
            : invite ? (
              <Section title="Join" mark="person" tone="accent" testid="join-invite">
                <Sheet verbs={[{ label: 'Join', run: () => void submit(), disabled: !ok, busy, testid: 'join-go' }]}>
                  <Field label="Your name" value={name} onChange={setName} onEnter={() => void submit()} inputRef={first} testid="join-name" />
                  {info.needs_email && <Field label="Email" value={email} onChange={setEmail} onEnter={() => void submit()} testid="join-email" />}
                </Sheet>
              </Section>
            ) : (
              <Section title="Sign in" mark="laptop" tone="accent" testid="join-device">
                <Sheet details={info.name ? [{ label: 'As', value: info.name }] : undefined}
                  verbs={[{ label: 'Sign in', run: () => void submit(), busy, testid: 'join-go' }]} />
              </Section>
            )}
    </Page>
  )
}

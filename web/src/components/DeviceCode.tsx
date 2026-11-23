// Another device, or someone else: a link is all it takes: Copy link. Opened in any browser on the other computer,
// it offers that computer's app, already tied, so it is in when it first opens (pages/Get.tsx);
// a phone signs in in the browser. Nothing is asked here: the link is the permission, so it is
// single use and short-lived and can be cancelled before use. Once used, the sheet says who
// came in, with Remove (the bottom bar says it too: lib/joined.ts). It stays the same while it
// can still be used (a sheet opened again shows the same one).
import { useEffect, useState } from 'react'
import { api } from '../api/client'
import type { AppLink, Joined, Reach } from '../api/types'
import { copyText } from '../lib/clipboard'
import { joinedWords, sayJoined } from '../lib/joined'
import { usePoll } from '../lib/poll'
import { useToast } from '../lib/toast'
import { Sheet } from '../kit'

const LOOPBACK = ['localhost', '127.0.0.1', '[::1]']

type Whom = AppLink['for_whom']

/** Where another device opens a link: this page's own origin, unless this browser is on the
 *  machine itself (then the server's network address). `shut`: only this computer can open
 *  it; `canChange`: this person, here, may open it to the network (Where it runs, the same
 *  choice: pages/settings/Connections.tsx). Null while asked. */
export function useReach(): { origin: string; shut: boolean; canChange: boolean } | null {
  const server = useReachFacts()
  if (!server) return null
  const url = LOOPBACK.includes(window.location.hostname) ? new URL(server.address) : new URL(window.location.origin)
  return { origin: url.origin, shut: LOOPBACK.includes(url.hostname), canChange: server.can_change }
}

/** Where it runs, shared by every row that shows it (a change says itself everywhere). */
export function useReachFacts(): Reach | undefined {
  return usePoll<Reach>('reach', api.deviceAddress, 60000).data
}

// A link stays while it can still be used: a sheet opened again (or elsewhere on this page)
// shows the same one, and only one of each kind is made at a time. A used, cancelled or nearly
// spent one is replaced; a use is said once, with Remove.
const kept: Record<Whom, AppLink | null> = { me: null, someone: null }
const making: Record<Whom, Promise<AppLink> | null> = { me: null, someone: null }
const LEFT_MS = 3 * 60_000 // less than this left: a fresh one
const LOOK_MS = 4000 // while the sheet is open and visible: is it still good?
const usable = (l: AppLink | null): l is AppLink => !!l && Date.parse(l.expires_at) - Date.now() > LEFT_MS
const makeLink = (w: Whom) => (making[w] ??= api.appLink(w).then((l) => { kept[w] = l; return l }).finally(() => { making[w] = null }))
const days = (l: AppLink) => Math.max(1, Math.round((Date.parse(l.expires_at) - Date.now()) / 86_400_000))

/** The link of this kind, kept true while shown. Once used, `used` says who came in (and
 *  no fresh link is made until that is removed or the sheet is opened again); `cancel` ends
 *  an unused one and a fresh one follows. */
function useAppLink(whom: Whom) {
  const toast = useToast()
  const [made, setMade] = useState<AppLink | null>(() => (usable(kept[whom]) ? kept[whom] : null))
  const [used, setUsed] = useState<Joined | null>(null)
  const [turn, setTurn] = useState(0) // a cancel or a remove looks again at once
  useEffect(() => {
    if (used) return
    let on = true, t = 0
    const look = async () => {
      if (!document.hidden) {
        try {
          let l = kept[whom]
          const now = usable(l) ? await api.appLinkLive(l.id) : null
          if (now?.joined) {
            sayJoined([now.joined], toast)
            kept[whom] = null
            if (on) setUsed(now.joined)
            return
          }
          if (!l || !now?.live) l = await makeLink(whom)
          if (on) setMade(l)
        } catch { /* the next look */ }
      }
      if (on) t = window.setTimeout(look, LOOK_MS)
    }
    void look()
    return () => { on = false; window.clearTimeout(t) }
  }, [whom, toast, turn, used])
  const cancel = async () => {
    if (!made) return
    try { await api.cancelLink(made.id) } catch (e) { toast.error(e); return }
    kept[whom] = null
    setMade(null)
    setTurn((n) => n + 1)
  }
  const remove = async () => {
    if (!used) return
    try { await api.removeLink(used.id) } catch (e) { toast.error(e); return }
    toast.show(used.for_whom === 'someone' ? `${used.name ?? 'They'} can’t get in now` : 'Signed out')
    setMade(null)
    setUsed(null)
  }
  return { made, used, cancel, remove }
}

/** The link, opened: how
 *  long it lasts (someone else's), Copy link and Cancel. Once used: who came in, and Remove. */
export function LinkSheet({ whom, origin }: { whom: Whom; origin: string }) {
  const { made, used, cancel, remove } = useAppLink(whom)
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    if (!copied) return
    const t = window.setTimeout(() => setCopied(false), 1600)
    return () => window.clearTimeout(t)
  }, [copied])
  if (used) {
    return <Sheet text={joinedWords(used)} testid="device-link-used"
      verbs={[{ label: 'Remove', run: () => void remove(), quiet: true, testid: 'device-link-remove' }]} />
  }
  if (!made) return null
  const full = `${origin}${made.path}`
  return (
    <Sheet testid="device-link"
      details={whom === 'someone' ? [{ label: 'Lasts', value: `Once, within ${days(made)} days`, testid: 'device-link-life' }] : undefined}
      verbs={[
        { label: copied ? 'Copied' : 'Copy link', run: () => { if (copyText(full)) setCopied(true) }, testid: 'device-link-copy' },
        { label: 'Cancel', run: () => void cancel(), testid: 'device-link-cancel' },
      ]} />
  )
}

/** Your own link for another device, where no row holds it (the account menu). */
export function OtherDevice() {
  const reach = useReach()
  return reach ? <LinkSheet whom="me" origin={reach.origin} /> : null
}

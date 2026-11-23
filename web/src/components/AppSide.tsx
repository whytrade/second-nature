// On every signed-in screen: the overlay's companion (Companion.tsx). In the desktop app only:
// the server learns this computer's
// name; and when what Home already returns says the server holds a newer build for this
// kind of computer, one quiet offer to take it now, in the one overlay (it waits there until
// answered; the app also takes it by itself on its next launch). Nothing here runs on a clock.
// Nothing in a browser.
import { useEffect, useRef } from 'react'
import { api } from '../api/client'
import type { Home } from '../api/types'
import { app, appInfo, inApp, nameThisComputer, newerVersion } from '../lib/app'
import { usePoll } from '../lib/poll'
import { useSession } from '../lib/session'
import { useToast } from '../lib/toast'
import { hud } from '../lib/hud'
import { Companion } from './Companion'

export function AppSide() {
  const { me } = useSession()
  const toast = useToast()
  const who = me?.user.id
  useEffect(() => { if (inApp() && who) void nameThisComputer() }, [who])
  const { data: home } = usePoll<Home>(inApp() && who ? 'home' : null, api.home)
  const offered = useRef('')
  const apps = JSON.stringify(home?.apps ?? {})
  useEffect(() => {
    if (!inApp() || !home?.apps) return
    void appInfo().then((i) => {
      const there = i ? home.apps?.[i.kind] : undefined
      if (!i || !there || !newerVersion(there, i.version) || offered.current === there) return
      offered.current = there
      // a copy from before the app could update itself refuses the call: say what to do,
      // never the refusal's own text
      const old = () => toast.error('This copy can’t update itself. Close it and open it again, or install it once more from Another device.')
      hud.offer({ id: 'update', text: 'A newer version is ready', action: { label: 'Update', run: () => { void app.update(true).catch(old) } } })
    })
  }, [apps]) // eslint-disable-line react-hooks/exhaustive-deps
  // the overlay's companion: it follows what the person is doing, on every signed-in screen
  return <Companion />
}

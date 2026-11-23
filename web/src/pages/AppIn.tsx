// The desktop app's first open: it lands here, with the tie its download carried after
// '#' (never in a server log) or with none. The tie brings this computer in once, as the
// person who downloaded it; one that is used, old or missing leads to the usual way in
// (on another computer: ask a signed-in screen; on the server's own: open it).
import { useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api/client'
import { Page } from '../kit'
import { appInfo, appSignedOut, inApp } from '../lib/app'
import { useSession } from '../lib/session'

export default function AppIn() {
  const { me, reload } = useSession()
  const nav = useNavigate()
  const once = useRef(false)
  useEffect(() => {
    if (once.current) return
    once.current = true
    const m = /(?:^#|&)tie=([a-z2-7]{16,40})(?:&|$)/i.exec(window.location.hash)
    window.history.replaceState(null, '', '/app') // the secret leaves the address at once
    void (async () => {
      if (me || !inApp()) { nav(me ? '/' : '/welcome', { replace: true }); return }
      const info = await appInfo()
      try {
        if (info) {
          await api.appTie({ token: m ? m[1].toLowerCase() : undefined, kind: info.kind })
          appSignedOut.set(false)
          await reload()
          nav('/', { replace: true })
          return
        }
      } catch { /* no live tie fits: the usual way in */ }
      nav('/welcome', { replace: true })
    })()
  }, [me, nav, reload])
  return <Page one testid="app-in"><div aria-busy="true" /></Page>
}

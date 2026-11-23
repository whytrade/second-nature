import { useCallback, useEffect, useRef, useState } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { api, ApiError, type Me } from './api/client'
import { Session } from './lib/session'
import { Shell } from './components/Shell'
import Home from './pages/Home'
import Project from './pages/Project'
import Files from './pages/Files'
import Settings from './pages/Settings'
import Welcome from './pages/Welcome'
import Join from './pages/Join'
import AppIn from './pages/AppIn'
import Get from './pages/Get'
import { ContextMenuHost } from './components/ContextMenu'
import { Button, Page, Parts, PackView, Section } from './kit'

export function App() {
  const [me, setMe] = useState<Me | null>(null)
  const [state, setState] = useState<'loading' | 'ready' | 'down'>('loading')
  const loc = useLocation()

  const reload = useCallback(async () => {
    try {
      const m = await api.me()
      setMe(m)
      setState('ready')
      return m
    } catch (e) {
      setMe(null)
      setState(e instanceof ApiError && e.status === 0 ? 'down' : 'ready')
      return null
    }
  }, [])
  useEffect(() => { void reload() }, [reload])
  // Signed in to a workspace nobody went into yet (an invited person, another device, one
  // opened from the list): it is entered quietly, once; the person is on Home meanwhile.
  const entered = useRef<string | null>(null)
  useEffect(() => {
    if (!me || me.tenant.onboarded || entered.current === me.tenant.id) return
    entered.current = me.tenant.id
    api.enter().then(() => reload()).catch(() => { /* entered on the next sign-in */ })
  }, [me, reload])

  if (state === 'loading') return <Page one><div aria-busy="true" /></Page>
  if (state === 'down') {
    return (
      <Page one>
        <Section title="Can’t reach the server" control={<Button onClick={() => { setState('loading'); void reload() }}>Try again</Button>} />
      </Page>
    )
  }

  const needsWelcome = !me
  return (
    <Session.Provider value={{ me, reload }}>
      <Routes>
        <Route path="/welcome" element={<Welcome />} />
        <Route path="/join/:token" element={<Join />} />
        <Route path="/join" element={<Join />} />
        <Route path="/app" element={<AppIn />} />
        <Route path="/get" element={<Get />} />
        <Route
          path="*"
          element={needsWelcome ? <Navigate to="/welcome" replace state={{ from: loc.pathname }} /> : (
            <Shell>
              <Routes>
                <Route path="/" element={<Home />} />
                <Route path="/p/:id" element={<Project />} />
                <Route path="/files" element={<Files />} />
                <Route path="/priors" element={<Navigate to="/settings/priors" replace />} />
                <Route path="/packs" element={<Navigate to="/settings/packs" replace />} />
                <Route path="/settings/*" element={<Settings />} />
                <Route path="/parts" element={<Parts />} /><Route path="/v/:pack/:view" element={<PackView />} />
                <Route path="*" element={<div className="page"><div className="empty">No page at {loc.pathname}.</div></div>} />
              </Routes>
            </Shell>
          )}
        />
      </Routes>
      <ContextMenuHost />
    </Session.Provider>
  )
}

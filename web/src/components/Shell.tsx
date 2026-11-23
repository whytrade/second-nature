import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, NavLink, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { Laptop, LogOut, Menu, Moon, Plus, Sun, Monitor, Check } from 'lucide-react'
import { api, type ProjectSummary } from '../api/client'
import type { Home } from '../api/types'
import { usePoll } from '../lib/poll'
import { useHidden } from '../lib/actions'
import { useHotkeys } from '../lib/hotkeys'
import { useTheme } from '../lib/theme'
import { useSession } from '../lib/session'
import { appSignedOut, forgetNamed, listProjectsInMenu } from '../lib/app'
import { setNavigator } from '../lib/feel'
import { useToast } from '../lib/toast'
import { PersonMark, ProgressRing } from './bits'
import { OrgMark, logoUrl } from './OrgMark'
import { learnColours } from '../lib/marks'
import { Glyph, Logo } from './Glyph'
import { Glass } from './glass/Glass'
import { OtherDevice } from './DeviceCode'
import { DeviceAsks } from './DeviceAsk'
import { AppSide } from './AppSide'
import { NewProjectDialog } from './NewProjectDialog'
import { menuOn } from './ContextMenu'
import { PackLinks } from '../kit/PackLinks'

export function Shell({ children }: { children: ReactNode }) {
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [newProject, setNewProject] = useState(false)
  const [params] = useSearchParams()
  const nav = useNavigate()
  const loc = useLocation()
  const taskId = params.get('task')

  useEffect(() => { setDrawerOpen(false) }, [loc.pathname])

  const { data: projects } = usePoll<{ projects: ProjectSummary[] }>('projects', api.projects)
  const sorted = [...(projects?.projects ?? [])].sort((a, b) => Number(a.is_inbox) - Number(b.is_inbox))
  useHotkeys({
    'g h': () => nav('/'),
    'g s': () => nav('/settings'),
    'g f': () => nav('/files'),
    'g p': () => nav('/settings/priors'),
    ...Object.fromEntries(sorted.slice(0, 9).map((p, i) => [`g ${i + 1}`, () => nav(`/p/${p.id}`)])),
  }, !taskId)

  // A task opens where it sits, in place: on Home or on its project's page (Home sends it on).
  useEffect(() => {
    if (taskId && loc.pathname !== '/' && !loc.pathname.startsWith('/p/')) nav(`/?task=${encodeURIComponent(taskId)}`, { replace: true })
  }, [taskId, loc.pathname, nav])

  // the desktop app's menu bar: its places go through the router; View > Projects lists these
  useEffect(() => { setNavigator((to) => nav(to)); return () => setNavigator(null) }, [nav])
  const menuList = sorted.map((p) => ({ id: p.id, name: p.name }))
  const menuKey = JSON.stringify(menuList)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { listProjectsInMenu(menuList) }, [menuKey])

  return (
    <div className="app">
      <header className="topbar">
        <button className="icon-btn" onClick={() => setDrawerOpen(true)} aria-label="Open navigation" data-testid="nav-open"><Menu /></button>
        <Link to="/" className="brand"><Logo size={18} /><span className="wordmark">second-self</span></Link>
        <TopbarNeeds />
      </header>
      {drawerOpen && <div className="side-scrim" onClick={() => setDrawerOpen(false)} />}
      <Sidebar open={drawerOpen} projects={sorted} onNewProject={() => setNewProject(true)} />
      <main className="main">{children}</main>
      {newProject && <NewProjectDialog onClose={() => setNewProject(false)} />}
      <DeviceAsks />
      <AppSide />
    </div>
  )
}

function useNeedsCount() {
  const { data } = usePoll<Home>('home', api.home)
  const hidden = useHidden()
  if (!data) return null
  return data.needs_you.filter((i) => i.type === 'stale' || !hidden.has(i.proposal.id)).length
}

function NeedsBadge({ n }: { n: number }) {
  return <span className="nav-needs" title={`${n} need you`} aria-label={`${n} need you`}>{n}</span>
}

function TopbarNeeds() {
  const n = useNeedsCount()
  if (!n) return null
  return <Link to="/" className="topbar-needs"><NeedsBadge n={n} /></Link>
}

function Sidebar({ open, projects, onNewProject }: { open: boolean; projects: ProjectSummary[]; onNewProject: () => void }) {
  const needs = useNeedsCount()
  const nav = useNavigate()
  const opens = (to: string) => menuOn([{ label: 'Open', run: () => nav(to), testid: 'menu-open' }])
  return (
    <nav className={`sidebar${open ? ' open' : ''}`} aria-label="Main" data-testid="sidebar">
      <Link to="/" className="brand"><Logo size={18} /><span className="wordmark">second-self</span></Link>
      <NavLink to="/" end className="nav-item" data-testid="nav-home" {...opens('/')}>
        <Glass name="home" tone="accent" size={20} /><span className="grow">Home</span>
        {needs ? <NeedsBadge n={needs} /> : null}
      </NavLink>
      <div className="nav-sec">
        <span>Projects</span>
        <button className="icon-btn" onClick={onNewProject} aria-label="New project" title="New project" data-testid="new-project"><Plus /></button>
      </div>
      {projects.map((p) => (
        <NavLink key={p.id} to={`/p/${p.id}`} className="nav-item" data-testid="nav-project" title={p.goal || p.name} {...opens(`/p/${p.id}`)}>
          {p.is_inbox ? <Glass name="inbox" tone="graphite" size={20} /> : <Glyph seed={p.id} hint={p.name} kind="project" size={20} />}
          <span className="grow">{p.name}</span>
          {p.needs_you > 0 ? <NeedsBadge n={p.needs_you} />
            : p.progress.total > 0 ? <ProgressRing done={p.progress.done} total={p.progress.total} size={13} /> : null}
        </NavLink>
      ))}
      <NavLink to="/files" className="nav-item nav-files" data-testid="nav-files" title="Files  g f" {...opens('/files')}>
        <Glass name="folder" tone="graphite" size={20} /><span className="grow">Files</span>
      </NavLink>
      <PackLinks />
      <SideFoot />
    </nav>
  )
}

const THEME_ICON = { system: Monitor, light: Sun, dark: Moon } as const

function SideFoot() {
  const { me, reload } = useSession()
  const theme = useTheme()
  const toast = useToast()
  const nav = useNavigate()
  const [menu, setMenu] = useState(false)
  // Another device, from wherever the person is: the address it opens (then it asks here)
  const [device, setDevice] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => { if (!menu) setDevice(false) }, [menu])
  useEffect(() => {
    if (!menu) return
    const h = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setMenu(false) }
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') setMenu(false) }
    document.addEventListener('mousedown', h)
    document.addEventListener('keydown', k)
    return () => { document.removeEventListener('mousedown', h); document.removeEventListener('keydown', k) }
  }, [menu])
  const logout = async () => {
    appSignedOut.set(true) // in the app: the person chose to; do not open a workspace for them again
    forgetNamed()
    try { await api.logout() } catch (e) { toast.error(e) }
    await reload()
    nav('/welcome')
  }
  const name = me?.user.name ?? ''
  // The colours people chose, for their marks wherever they appear: once per sign-in, no timer.
  useEffect(() => {
    if (!me) return
    learnColours([{ name: me.user.name, color: me.user.color }])
    api.people().then((r) => learnColours(r.people)).catch(() => undefined)
  }, [me])
  return (
    <div className="side-foot" ref={ref}>
      <button className="user-chip" onClick={() => setMenu((m) => !m)} data-testid="user-menu" aria-haspopup="menu" aria-expanded={menu} title={me ? `${name} · ${me.tenant.name}` : undefined}>
        <span className="avatar" title={name} style={{ width: 22, height: 22 }}><PersonMark name={name || 'you'} color={me?.user.color} size={22} /></span>
        <span className="who"><b>{name}</b><span className="who-ws">{me?.tenant.logo && <OrgMark logo={logoUrl(me.tenant.logo)} height={14} maxWidth={44} />}<span>{me?.tenant.name}</span></span></span>
      </button>
      <NavLink to="/settings" className="icon-btn nav-settings" aria-label="Settings" title="Settings  g s" data-testid="nav-settings"><Glass name="gear" tone="graphite" size={20} /></NavLink>
      {menu && (
        <div className="menu-pop" role="menu" style={{ bottom: 44, left: 0, right: 0 }}>
          {(['system', 'light', 'dark'] as const).map((p) => {
            const I = THEME_ICON[p]
            return (
              <button key={p} onClick={() => theme.set(p)} role="menuitemradio" aria-checked={theme.pref === p}>
                <I /><span style={{ textTransform: 'capitalize' }}>{p}</span>
                {theme.pref === p && <Check className="check" />}
              </button>
            )
          })}
          <div className="sep" />
          {device ? <div className="menu-device" data-testid="menu-device-code"><OtherDevice /></div>
            : <button onClick={() => setDevice(true)} data-testid="menu-device"><Laptop />Another device</button>}
          <button onClick={logout}><LogOut />Sign out</button>
        </div>
      )}
    </div>
  )
}

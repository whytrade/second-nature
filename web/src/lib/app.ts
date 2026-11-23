// The desktop app around this page, when there is one (desktop/): a few typed calls to
// its native side, which answers only this page's own address. In a browser every call
// here is null and nothing changes. The app gives this page `window.desktopApp`.
import { api } from '../api/client'
import { os } from './feel'
import { refresh } from './poll'

export type AppKind = 'mac' | 'windows' | 'linux'
/** This computer, as the app knows it. */
export type AppInfo = { name: string; kind: AppKind; version: string }
/** Agent sessions on this computer: counted by name only (nothing opened). `sent`: some
 *  went to this workspace before; `changed`: they differ from what went last; `consented`:
 *  the person said yes once (asked by the app itself). */
export type SessionsLook = { count: number; sent: boolean; changed: boolean; consented: boolean }

type Bridge = { version: string; call: (cmd: string, args?: Record<string, unknown>) => Promise<unknown> }

const bridge = (): Bridge | null => (window as unknown as { desktopApp?: Bridge }).desktopApp ?? null

/** In the desktop app's window. */
export const inApp = () => bridge() !== null

async function call<T>(cmd: string, args?: Record<string, unknown>): Promise<T | null> {
  const b = bridge()
  if (!b) return null
  return (await b.call(cmd, args)) as T
}

let info: Promise<AppInfo | null> | null = null
/** This computer's own name and kind (asked once). */
export const appInfo = () => (info ??= call<AppInfo>('app_info').catch(() => null))

export const app = {
  sessionsLook: () => call<SessionsLook>('sessions_look'),
  /** The request body the sessions route takes, `{files: [...]}`, built by the app from
   *  this computer's agent sessions (each file's opening part). The first time, the app
   *  itself asks the person before anything is read. */
  sessionsRead: () => call<ArrayBuffer>('sessions_read'),
  /** What was just read went in. */
  sessionsSent: () => call<SessionsLook>('sessions_sent'),
  /** One spoken line through the system's own speech recognition (Windows). */
  voiceListen: () => call<{ text: string }>('voice_listen'),
  voiceStop: () => call<null>('voice_stop'),
  /** A newer build on this server: look (`version`), or take it now (the app comes back). */
  update: (apply = false) => call<{ version: string | null }>('update', { apply }),
}

/** Whether `a` is a later version than `b` (x.y.z). */
export function newerVersion(a: string | undefined, b: string | undefined): boolean {
  const p = (v?: string) => (v ?? '').split('.').map((x) => parseInt(x, 10))
  const x = p(a), y = p(b)
  if (x.length !== 3 || y.length !== 3 || [...x, ...y].some(Number.isNaN)) return false
  for (let i = 0; i < 3; i++) if (x[i] !== y[i]) return x[i] > y[i]
  return false
}

let here: Promise<boolean> | null = null
/** The computer that runs the server (it reads its own agent sessions itself). */
export const onServersComputer = () => (here ??= api.authMode().then((m) => m.this_machine).catch(() => false))

let bringing: Promise<void> | null = null
/** New agent sessions from this computer, brought in at the moments they matter (a task
 *  given, Start pressed, what was brought opened), never on a clock: only once the person
 *  said yes, and only when something changed since the last send (a local look at names,
 *  sizes and times; nothing is read otherwise). It runs behind: nothing waits for it (the
 *  promise is for a screen that shows it is under way). */
export function bringNewSessions(again = false): Promise<void> {
  if (!inApp()) return Promise.resolve()
  if (bringing) return bringing
  bringing = (async () => {
    if (await onServersComputer()) return
    const look = await app.sessionsLook()
    // `again`: what went in before was kept without its projects; send it once more
    if (!look?.consented || !look.count || !(look.changed || (again && look.sent))) return
    const body = await app.sessionsRead()
    if (!body) return
    await api.addAgentSessionsBody(body)
    await app.sessionsSent()
    refresh('brought'); refresh('agent-sessions'); refresh(/^sessions:/)
  })().catch(() => undefined).finally(() => { bringing = null })
  return bringing
}

let listed = ''
/** A Mac app's menu bar lists the projects under View > Projects (told when they change;
 *  elsewhere, and in a browser, nothing happens). */
export function listProjectsInMenu(projects: { id: string; name: string }[]): void {
  if (!inApp() || os !== 'mac') return
  const key = JSON.stringify(projects)
  if (key === listed) return
  listed = key
  void call('menu_projects', { projects }).catch(() => undefined)
}

/** The person signed out in the app on purpose: do not open a workspace for them again. */
const OUT = 'app.signed-out'
export const appSignedOut = {
  get: () => { try { return localStorage.getItem(OUT) === '1' } catch { return false } },
  set: (v: boolean) => { try { if (v) localStorage.setItem(OUT, '1'); else localStorage.removeItem(OUT) } catch { /* private window */ } },
}

let named: Promise<void> | null = null
/** Tell the server the name of the computer this sign-in is on, once per page load (it
 *  names agent sessions from here and this computer in Settings). Nothing in a browser. */
export function nameThisComputer(): Promise<void> {
  if (!inApp()) return Promise.resolve()
  return (named ??= (async () => {
    const i = await appInfo()
    if (i?.name) await api.appDevice({ name: i.name, kind: i.kind }).catch(() => { named = null })
  })())
}
/** After signing in or out the name is told again. */
export const forgetNamed = () => { named = null }

const AGAIN = 'app.sessions-again'
/** Sessions read before projects were kept, or before each session was kept to be read:
 *  bring this computer's in once more, behind, so they open to their projects and can be
 *  read (once per window; only after the person's yes). */
export function bringSessionsAgain(): Promise<void> | null {
  if (!inApp()) return null
  try { if (sessionStorage.getItem(AGAIN)) return null; sessionStorage.setItem(AGAIN, '1') } catch { return null }
  // after any send already under way (it may not have been this one)
  return (bringing ?? Promise.resolve()).then(() => bringNewSessions(true))
}

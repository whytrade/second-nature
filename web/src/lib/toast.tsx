// Toasts: the same two calls everywhere (`show`, `error`), shown by the one overlay
// (components/Hud.tsx), never a stack of their own. An error is said in plain words: the
// common ones by what happened, anything else as one short neutral line; never a status
// code or the raw text of a failure.
import { createContext, useContext, type ReactNode } from 'react'
import { hud, type HudAction } from './hud'
import { Hud } from '../components/Hud'

type Ctx = { show: (msg: string, o?: { err?: boolean; action?: HudAction }) => void; error: (e: unknown) => void }

const show: Ctx['show'] = (msg, o) => hud.fact(msg, { err: o?.err, action: o?.action })
const error: Ctx['error'] = (e) => hud.fact(plainError(e), { err: true })
const ToastCtx = createContext<Ctx>({ show, error })

/** Words a person can read for a failure. Our own sentences (a string) pass as they are. */
export function plainError(e: unknown): string {
  if (typeof e === 'string') return readable(e) ?? 'That didn’t work'
  const status = (e as { status?: number } | null)?.status
  const msg = e instanceof Error ? e.message : ''
  if (status === 0 || /unreachable|failed to fetch|network ?error|load failed/i.test(msg)) return 'Can’t reach the server'
  if (status === 401) return 'Signed out. Sign in again.'
  if (status === 403) return 'Not allowed here'
  if (status === 404) return 'It’s no longer there'
  if (status === 413) return 'Too large to take'
  if (status === 429) return 'Too many at once. Try again in a moment.'
  if (status && status >= 500) return 'Something went wrong on the server'
  return readable(msg) ?? (status === 409 ? 'That changed meanwhile' : 'That didn’t work')
}

/** A short sentence meant for a person, or null (a code, a trace, a status line, JSON). */
function readable(m: string): string | null {
  const t = m.trim()
  if (!t || t.length > 140 || /\n|[{}[\]<>]|^\d{3}\b|\b(error|exception|traceback|undefined|null|stack)\b|https?:|\w+\.\w+\(|=>/i.test(t)) return null
  return t.charAt(0).toUpperCase() + t.slice(1)
}

export function ToastProvider({ children }: { children: ReactNode }) {
  return (
    <ToastCtx.Provider value={{ show, error }}>
      {children}
      <Hud />
    </ToastCtx.Provider>
  )
}
export const useToast = () => useContext(ToastCtx)

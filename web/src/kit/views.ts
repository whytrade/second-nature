// The pack views API (backend/routers/views.py): what installed packs declare as data.
import { ApiError } from '../api/client'

export type ViewRef = { pack: string; key: string; name: string; mark: string }
export type Ask = { name: string; label: string; required: boolean; value: unknown; kind: 'text' | 'number' | 'pick'; options?: string[]; minimum?: number; maximum?: number; step?: number | 'any'; max?: number | null }
export type ViewVerb = { label: string; effect: string; asks_a_person: boolean; ask: Ask[] }
export type ViewRow = { title: string; facts: string[]; details: { label: string; value: string }[]; text: string | null; video: string | null; image: string | null; args: Record<string, unknown> }
export type ViewSection = { key: string; name: string; mark: string | null; verb: ViewVerb | null; control: ViewVerb | null; rows: ViewRow[]; error: string | null }
export type ViewData = { view: ViewRef; sections: ViewSection[] }
export type RunResult = { status: 'ok' | 'queued' | 'needs_person'; tool: string; task?: string; proposal_id?: string; output?: Record<string, unknown> }

async function call<T>(method: 'GET' | 'POST', path: string, body?: unknown): Promise<T> {
  let res: Response
  try {
    res = await fetch(`/api${path}`, {
      method, credentials: 'include',
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new ApiError(0, 'Server unreachable')
  }
  if (!res.ok) {
    let detail = ''
    try { const j = await res.json(); if (typeof j?.detail === 'string') detail = j.detail } catch { /* not json */ }
    throw new ApiError(res.status, detail || res.statusText)
  }
  return res.json() as Promise<T>
}

const seg = encodeURIComponent
export const views = {
  list: () => call<{ views: ViewRef[] }>('GET', '/views'),
  read: (pack: string, key: string) => call<ViewData>('GET', `/views/${seg(pack)}/${seg(key)}`),
  run: (pack: string, key: string, section: string, b: { row?: Record<string, unknown> | null; input?: Record<string, unknown> }) =>
    call<RunResult>('POST', `/views/${seg(pack)}/${seg(key)}/${seg(section)}/run`, b),
}

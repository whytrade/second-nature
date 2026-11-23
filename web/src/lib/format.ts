export function ago(isoStr: string | null | undefined, now = Date.now()): string {
  if (!isoStr) return ''
  const s = Math.max(0, Math.round((now - new Date(isoStr).getTime()) / 1000))
  if (s < 45) return 'now'
  const m = Math.round(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.round(m / 60)
  if (h < 24) return `${h}h`
  const d = Math.round(h / 24)
  if (d < 30) return `${d}d`
  return new Date(isoStr).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

export function agoLong(isoStr: string | null | undefined): string {
  const a = ago(isoStr)
  if (!a || a === 'now') return 'just now'
  const n = parseInt(a, 10)
  const unit = a.endsWith('m') ? 'min' : a.endsWith('h') ? 'hour' : a.endsWith('d') ? 'day' : ''
  if (!unit) return a
  return `${n} ${unit}${n === 1 || unit === 'min' ? '' : 's'}`
}

/** Why a piece of work sits where it does (backend/engine/order.py), as one fact:
 *  urgent, or its day: "2d late", "today", "Fri", "Dec 3". Nothing for finished work. */
export function placedBy(t: { urgent?: boolean; day?: string | null; status?: string } | null | undefined, now = new Date()): string | null {
  if (!t || t.status === 'done' || t.status === 'cancelled') return null
  if (t.urgent) return 'urgent'
  if (!t.day) return null
  const [y, m, d] = t.day.split('-').map(Number)
  const day = new Date(y, m - 1, d)
  const days = Math.round((day.getTime() - new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()) / 86400000)
  if (days < 0) return `${-days}d late`
  if (days === 0) return 'today'
  if (days < 7) return day.toLocaleDateString(undefined, { weekday: 'short' })
  return day.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

export function clock(isoStr: string | null | undefined): string {
  if (!isoStr) return ''
  return new Date(isoStr).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
}

export function money(micros: number | null | undefined): string {
  const v = (micros || 0) / 1_000_000
  if (v === 0) return '$0'
  if (v < 0.01) return '<$0.01'
  return `$${v < 10 ? v.toFixed(2) : v.toFixed(1)}`
}

export function tokens(n: number | null | undefined): string {
  const v = n || 0
  if (v < 1000) return `${v} tok`
  if (v < 1_000_000) return `${Math.round(v / 100) / 10 >= 10 ? Math.round(v / 1000) : (Math.round(v / 100) / 10)}k tok`
  return `${(v / 1_000_000).toFixed(1)}M tok`
}

export function bytes(n: number | null | undefined): string {
  if (n == null) return ''
  if (n < 1024) return `${n} B`
  if (n < 1024 ** 2) return `${Math.round(n / 1024)} KB`
  if (n < 1024 ** 3) return `${Math.round(n / 1024 ** 2)} MB`
  return `${(n / 1024 ** 3).toFixed(1)} GB`
}

/** Render a prior/arg value as short text. */
export function fmtValue(v: unknown): string {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'boolean') return v ? 'yes' : 'no'
  if (typeof v === 'string' || typeof v === 'number') return String(v)
  if (Array.isArray(v)) return v.map(fmtValue).join(', ')
  if (typeof v === 'object') {
    const o = v as Record<string, unknown>
    // capability suggestion {suggested, why, needs}: the value means "install this pack"
    if ('suggested' in o || 'install' in o) return (o.install ?? o.suggested) === false ? "don't install" : 'install'
    return JSON.stringify(v)
  }
  return String(v)
}

/** Parse an edited text back into the value's original type. */
export function parseLike(text: string, like: unknown): unknown {
  const t = text.trim()
  if (typeof like === 'number') { const n = Number(t); return Number.isFinite(n) ? n : t }
  if (typeof like === 'boolean') return /^(y|yes|true|1|on)$/i.test(t)
  if (like && typeof like === 'object') { try { return JSON.parse(t) } catch { return t } }
  return t
}

export function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean)
  if (!parts.length) return '?'
  return (parts[0][0] + (parts.length > 1 ? parts[parts.length - 1][0] : '')).toUpperCase()
}

export function hue(name: string): number {
  let h = 0
  for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) >>> 0
  return h % 360
}

export const pluralize = (n: number, one: string, many = one + 's') => `${n} ${n === 1 ? one : many}`

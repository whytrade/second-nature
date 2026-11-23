import type { ReactNode } from 'react'
import {
  CircleHelp, FileDiff, Hourglass, Lightbulb, ListTree, OctagonAlert,
  Sparkles, TriangleAlert, CornerDownRight, type LucideIcon,
} from 'lucide-react'
import type { Colour, Proposal, TaskRow } from '../api/types'
import { colourOf, toneOf, useChosenColour } from '../lib/marks'
import { Glyph } from './Glyph'
import { Glass, type GlassName, type GlassTone } from './glass/Glass'

export const PROPOSAL_KIND: Record<Proposal['kind'] | 'stale', { icon: LucideIcon; label: string }> = {
  plan: { icon: ListTree, label: 'Plan' },
  change: { icon: FileDiff, label: 'Review' },
  scope: { icon: CornerDownRight, label: 'Scope' },
  insight: { icon: Lightbulb, label: 'Insight' },
  risk: { icon: TriangleAlert, label: 'Risk' },
  blocker: { icon: OctagonAlert, label: 'Blocker' },
  question: { icon: CircleHelp, label: 'Question' },
  fact: { icon: Sparkles, label: 'Learned' },
  stale: { icon: Hourglass, label: 'Silent' },
}

/** Kind as a glass icon in its colour; the word lives in the tooltip and for screen readers. */
export const KIND_GLASS: Record<Proposal['kind'] | 'stale', [GlassName, GlassTone]> = {
  plan: ['list', 'accent'], change: ['file', 'accent'], scope: ['branch', 'graphite'], insight: ['lightbulb', 'amber'],
  risk: ['warning', 'amber'], blocker: ['blocker', 'red'], question: ['question', 'accent'], fact: ['sparkle', 'amber'], stale: ['hourglass', 'amber'],
}
export function KindMark({ kind, size = 20 }: { kind: Proposal['kind'] | 'stale'; size?: number }) {
  const [name, tone] = KIND_GLASS[kind] ?? ['file', 'graphite']
  return <span className={`kmark k-${kind}`} title={PROPOSAL_KIND[kind]?.label}><Glass name={name} tone={tone} size={size} title={PROPOSAL_KIND[kind]?.label} /></span>
}

/** Status ring: dashed = queued, half = running, amber notch = waiting, green check = done. */
export function StatusRing({ status, size = 14 }: { status: TaskRow['status']; size?: number }) {
  const c = size / 2
  const r = c - 1.25
  const common = { className: 'ring', width: size, height: size, viewBox: `0 0 ${size} ${size}`, 'aria-label': status, role: 'img' as const }
  switch (status) {
    case 'done':
      return (
        <svg {...common}>
          <title>done</title>
          <circle cx={c} cy={c} r={c - 0.5} fill="var(--green)" />
          <path d={`M${size * 0.3} ${c} l${size * 0.15} ${size * 0.15} l${size * 0.27} -${size * 0.3}`} fill="none" stroke="var(--panel)" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      )
    case 'running':
      return (
        <svg {...common}>
          <title>running</title>
          <circle cx={c} cy={c} r={r} fill="none" stroke="var(--text-2)" strokeWidth="1.5" />
          <path d={`M${c} ${c} L${c} ${c - r + 2} A${r - 2} ${r - 2} 0 0 1 ${c} ${c + r - 2} Z`} fill="var(--text-2)" />
        </svg>
      )
    case 'waiting':
      return (
        <svg {...common}>
          <title>waiting</title>
          <circle cx={c} cy={c} r={r} fill="none" stroke="var(--amber)" strokeWidth="1.5" />
          <rect x={c - 2.2} y={c - 2.5} width="1.6" height="5" rx="0.6" fill="var(--amber)" />
          <rect x={c + 0.6} y={c - 2.5} width="1.6" height="5" rx="0.6" fill="var(--amber)" />
        </svg>
      )
    case 'failed':
      return (
        <svg {...common}>
          <title>failed</title>
          <circle cx={c} cy={c} r={r} fill="none" stroke="var(--red)" strokeWidth="1.5" />
          <path d={`M${c - 2} ${c - 2} l4 4 M${c + 2} ${c - 2} l-4 4`} stroke="var(--red)" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
      )
    case 'cancelled':
      return (
        <svg {...common}>
          <title>cancelled</title>
          <circle cx={c} cy={c} r={r} fill="none" stroke="var(--text-4)" strokeWidth="1.5" />
          <path d={`M${c - 2.5} ${c + 2.5} L${c + 2.5} ${c - 2.5}`} stroke="var(--text-4)" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
      )
    default:
      return (
        <svg {...common}>
          <title>queued</title>
          <circle cx={c} cy={c} r={r} fill="none" stroke="var(--text-3)" strokeWidth="1.5" strokeDasharray="2.2 2" />
        </svg>
      )
  }
}

/** A person: their generated glyph (no initials, ever). `.avatar[title]` is the hook tests use. */
/** A person's mark: the person glass in their colour (the one they chose, else from the name). */
export function PersonMark({ name, color, size = 20, title, className }: { name: string; color?: Colour | null; size?: number; title?: string; className?: string }) {
  const seen = useChosenColour(name)
  const t = toneOf(colourOf(name, color ?? seen))
  return <Glass name="person" size={size} tone={t.tone} hue={t.hue} title={title} className={`gl gl-person${className ? ` ${className}` : ''}`} />
}

export function Avatar({ name, size = 20, color }: { name: string; size?: number; color?: Colour | null }) {
  return (
    <span className="avatar" title={name} style={{ width: size, height: size }}>
      <PersonMark name={name} color={color} size={size} title={name} />
    </span>
  )
}

export function ProjectMark({ id, name, size = 16, inbox }: { id: string; name: string; size?: number; inbox?: boolean }) {
  if (inbox) return <Glass name="inbox" tone="graphite" size={size} title={name} />
  return <Glyph seed={id} hint={name} kind="project" size={size} title={name} />
}

export function Empty({ icon, children, testid }: { icon?: ReactNode; children: ReactNode; testid?: string }) {
  return <div className="empty" data-testid={testid}>{icon}{children}</div>
}

export function SkeletonCards({ n = 3 }: { n?: number }) {
  return <div aria-busy="true" data-testid="skeleton">{Array.from({ length: n }, (_, i) => <div key={i} className="skel skel-card" style={{ opacity: 1 - i * 0.22 }} />)}</div>
}
export function SkeletonLines({ n = 4 }: { n?: number }) {
  return <div aria-busy="true">{Array.from({ length: n }, (_, i) => <div key={i} className="skel skel-line" style={{ width: `${88 - ((i * 17) % 40)}%` }} />)}</div>
}

export function ProgressBar({ done, total }: { done: number; total: number }) {
  const pct = total ? Math.round((done / total) * 100) : 0
  return <span className={`pbar${total && done === total ? ' full' : ''}`} role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}><i style={{ width: `${pct}%` }} /></span>
}

/** Completion as a ring: the arc is done/total; full turns green. */
export function ProgressRing({ done, total, size = 14, accent, label }: { done: number; total: number; size?: number; accent?: boolean; label?: string }) {
  const c = size / 2
  const r = c - 1.4
  const len = 2 * Math.PI * r
  const frac = total ? Math.min(1, done / total) : 0
  const full = total > 0 && done >= total
  const tip = label ?? `${done}/${total} done`
  return (
    <svg className="pring" width={size} height={size} viewBox={`0 0 ${size} ${size}`} role="img" aria-label={tip}>
      <title>{tip}</title>
      <circle cx={c} cy={c} r={r} fill="none" stroke="var(--border-2)" strokeWidth={1.8} />
      {frac > 0 && (
        <circle
          cx={c} cy={c} r={r} fill="none" strokeWidth={1.8} strokeLinecap="round"
          stroke={full ? 'var(--green)' : accent ? 'var(--accent)' : 'var(--text-2)'}
          strokeDasharray={`${len * frac} ${len}`} transform={`rotate(-90 ${c} ${c})`}
        />
      )}
    </svg>
  )
}

// What was brought, piece by piece, inside Home's "From what you brought" (Brought.tsx), as
// kit Rows: each folder or repository, and each computer's agent sessions and the chat
// export, opening to their projects or topics with how many each holds; a project of agent
// sessions opens to its sessions, newest first, each one readable in place (Kept.tsx). Each
// piece has one verb: Leave out (it is not relevant: nothing of it is read, now or when
// more of it comes) or, once left out, Put back. Nothing is deleted.
import { useState } from 'react'
import type { BroughtPiece, BroughtSource, PieceRef } from '../../api/types'
import { pluralize } from '../../lib/format'
import type { GlassName } from '../../components/glass/Glass'
import { Row, Sheet } from '../../kit'
import { BringAgain, Project } from './Kept'

const ICON: Record<BroughtSource['kind'], GlassName> = { folder: 'folder', repo: 'branch', sessions: 'bot', chat: 'message' }
const SHOWN = 8

const day = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
const span = (p: BroughtPiece) => (p.from && p.to ? (p.from === p.to ? day(p.from) : `${day(p.from)} to ${day(p.to)}`) : undefined)

type OnSet = (id: string, name: string, relevant: boolean) => void

/** One piece: its mark, its name, how much, and one verb. */
function Piece({ id, mark, name, much, off, when, busy, onSet, kind }: {
  id: string | null; mark?: GlassName; name: string; much?: string; off: boolean; when?: string; busy: boolean; onSet: OnSet; kind?: string
}) {
  return (
    <Row mark={mark ?? null} title={<span data-testid="brought-piece-name">{name}</span>} facts={[off ? 'Left out' : much, when]} testid={kind ? 'brought-source' : 'brought-piece'}
      verb={id ? { label: off ? 'Put back' : 'Leave out', busy, run: () => onSet(id, name, off), testid: off ? 'brought-piece-back' : 'brought-piece-out' } : undefined}
      attrs={{ 'data-off': off ? 'true' : undefined, 'data-kind': kind }} />
  )
}

/** A computer's agent sessions or the chat export: opens to its projects or topics. */
function Group({ s, busy, onSet }: { s: BroughtSource; busy: string | null; onSet: OnSet }) {
  const [open, setOpen] = useState(false)
  const [all, setAll] = useState(false)
  const pieces = s.pieces ?? []
  const shown = all ? pieces : pieces.slice(0, SHOWN)
  const off = pieces.filter((p) => p.off).length
  return (
    <Row mark={ICON[s.kind]} title={s.name} facts={[pluralize(s.count, s.unit), off > 0 ? `${off} left out` : null]}
      open={open} onOpen={() => setOpen(!open)} testid="brought-source" attrs={{ 'data-kind': s.kind }}>
      <Sheet text={s.grouped ? null : 'Bring these in again to see their projects.'}
        show={<>
          {s.grouped && s.kind === 'sessions' && <BringAgain c={s} />}
          {shown.map((p, i) => (s.kind === 'sessions'
            ? <Project key={p.key ?? `${p.name}-${i}`} machine={s.key} p={p} busy={busy === p.id} onSet={onSet} />
            : <Piece key={p.id ?? `${p.name}-${i}`} id={p.id} name={p.name} much={pluralize(p.count, p.unit)} off={p.off} when={span(p)}
              busy={busy === p.id} onSet={onSet} />
          ))}
          {pieces.length > shown.length && <Row mark={null} title={`${pieces.length - shown.length} more`} onOpen={() => setAll(true)} testid="brought-more" />}
        </>} />
    </Row>
  )
}

export function BroughtList({ sources, leftOut, busy, onSet }: { sources: BroughtSource[]; leftOut: PieceRef[]; busy: string | null; onSet: OnSet }) {
  const [open, setOpen] = useState(false)
  if (!sources.length && !leftOut.length) return null
  return (
    <Row mark="inbox" title="What you brought" open={open} onOpen={() => setOpen(!open)} testid="brought-list-open">
      <Sheet show={<>
        {sources.map((s) => (s.pieces ? <Group key={s.key} s={s} busy={busy} onSet={onSet} />
          : <Piece key={s.key} kind={s.kind} mark={ICON[s.kind]} id={s.piece?.id ?? null} name={s.name} much={pluralize(s.count, s.unit)} off={!!s.off} busy={busy === s.piece?.id} onSet={onSet} />))}
        {leftOut.map((p) => <Piece key={p.id} kind="left" mark="folder" id={p.id} name={p.name} off busy={busy === p.id} onSet={onSet} />)}
      </>} />
    </Row>
  )
}

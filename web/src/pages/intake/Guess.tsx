// The pieces of a read, as Home shows them (pages/intake/Brought.tsx), as kit Rows. Code read
// the person's material into plain facts; a model worded guesses that cite them, and code
// dropped any it could not check. What they do is one row (opened, its words to correct the
// reading); each place to start is one row, opened to why it fits, what it cannot do here
// and the rows behind it. A guess waits (a ring) until said yes to.
// Opened, the pieces of work it rests on (a project of agent sessions, a folder, a
// repository, a topic), each with one verb that leaves that piece out of everything read
// (Not now only sets the one suggestion aside for now).
import { useState } from 'react'
import type { Evidence, IntakeRead, IntakeWant, PieceRef } from '../../api/types'
import { menuOnButtons } from '../../components/ContextMenu'
import { Field, Row, Sheet } from '../../kit'

/** The pieces of work a guess rests on, each with one verb: that piece is not relevant. */
function leaveOut(pieces: PieceRef[] | undefined, busy: boolean, onLeave?: (p: PieceRef) => void) {
  if (!pieces?.length || !onLeave) return null
  return pieces.slice(0, 3).map((p) => (
    <Row key={p.id} mark="folder" title={p.name} testid="leave-out-piece"
      verb={{ label: 'Leave out', busy, run: () => onLeave(p), testid: 'leave-out' }} />
  ))
}

/** What they do: one row. Yes says it is right; opened, its words read again as said. */
export function Who({ who, busy, onYes, onSay, onLeave }: {
  who: NonNullable<IntakeRead['who']>; busy: boolean; onYes: () => void; onSay: (words: string) => void
  /** a piece it rests on is not relevant (shown only when there is more than one to tell apart) */ onLeave?: (p: PieceRef) => void
}) {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState(who.claim)
  const say = () => { const t = text.trim(); setOpen(false); if (t && t !== who.claim) onSay(t) }
  return (
    <Row state={who.confirmed ? 'done' : 'waiting'} title={<span data-testid="onb-who-text">{who.claim}</span>} facts={['What you do']}
      verb={who.confirmed ? undefined : { label: 'Yes', busy, run: onYes, testid: 'onb-who-yes' }}
      open={open} onOpen={() => { setText(who.claim); setOpen((o) => !o) }} testid="onb-who" attrs={{ 'data-confirmed': who.confirmed ? 'true' : undefined }}>
      <Sheet show={leaveOut(who.pieces, busy, onLeave)}>
        <Field value={text} onChange={setText} onEnter={say} describe="What you do" testid="onb-who-edit" />
      </Sheet>
    </Row>
  )
}

/** One place to start: its title and one verb. Opened, why it fits and what it cannot do; the rows behind it one more press. */
export function Want({ w, byId, busy, onStart, onAside, onLeave }: {
  w: IntakeWant; byId: Record<string, Evidence>; busy: boolean; onStart: () => void; onAside: () => void
  /** a piece it rests on is not relevant (shown only when there is more than one to tell apart) */ onLeave?: (p: PieceRef) => void
}) {
  const [open, setOpen] = useState(false)
  const [rows, setRows] = useState(false)
  const cited = w.cites.map((c) => byId[c]).filter((e): e is Evidence => !!e && hasPeek(e))
  return (
    <Row mark="flag" title={<span data-testid="onb-want-pick">{w.title}</span>} verb={{ label: 'Start', busy, run: onStart, testid: 'onb-want-start' }}
      open={open} onOpen={() => setOpen(!open)} testid="onb-want" attrs={menuOnButtons()}>
      {/* why it fits and what it cannot do, then the rows behind it and its verbs */}
      <Sheet text={w.why} details={w.limit ? [{ label: 'Not here', value: w.limit, testid: 'onb-want-limit' }] : undefined} />
      <Sheet
        show={<>
          {cited.length > 0 && (
            <Row mark="file" title="Source" open={rows} onOpen={() => setRows(!rows)} testid="onb-want-show">
              <Sheet text={cited.map(peekText).join('\n\n')} testid="onb-peek" />
            </Row>
          )}
          {leaveOut(w.pieces, busy, onLeave)}
        </>}
        verbs={[{ label: 'Start', busy, run: onStart, testid: 'onb-want-start' }, { label: 'Not now', run: onAside, testid: 'onb-want-aside' }]} />
    </Row>
  )
}

const hasPeek = (e: Evidence) => !!(e.peek.rows?.length || e.peek.lines?.length)

/** The real rows or lines behind a fact, as plain lines (no table). */
function peekText(e: Evidence): string {
  const cols = e.peek.columns ?? []
  const rows = e.peek.rows ?? []
  return [
    `${e.file} ${e.detail}`,
    ...(cols.length && rows.length ? [cols.join(' · ')] : []),
    ...rows.map((r) => r.map((c) => c || '(empty)').join(' · ')),
    ...(e.peek.lines ?? []),
  ].join('\n')
}

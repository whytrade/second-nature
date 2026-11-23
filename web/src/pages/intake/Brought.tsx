// Home: what was brought, read. It lands here as it is read (behind; this polls), as
// guesses to take up or ignore: what they do (correct it, or say yes), and a few places to
// start, each with one verb. Start asks the planner for a plan: a proposal in Needs you,
// to accept or dismiss; nothing runs before. A place set aside is not offered again; the
// whole of it can be put away. Without a model, what the files show, and Read once a model
// is there. Nothing here is asked: it can be left alone. A piece of what was brought that is
// not relevant (a project of agent sessions, a folder, a topic) is left out from a guess that
// rests on it, or from What you brought (BroughtList); it is read again behind, and lands here.
import { useEffect, useMemo, useState } from 'react'
import { api } from '../../api/client'
import type { Brought as BroughtT, PieceRef } from '../../api/types'
import { mutate, refresh, usePoll } from '../../lib/poll'
import { useToast } from '../../lib/toast'
import { Button, Row, Section } from '../../kit'
import { Want, Who } from './Guess'
import { BroughtList } from './BroughtList'
import { bringNewSessions, bringSessionsAgain } from '../../lib/app'
import { useSessionsAgain } from './Kept'

const KEY = 'brought'

/** `onShown`: whether it has anything on screen (Home leaves out its empty-workspace drop then). */
export function Brought({ onShown }: { onShown?: (shown: boolean) => void }) {
  useEffect(() => { bringNewSessions() }, []) // what was brought, opened: new sessions from here come in
  const toast = useToast()
  const [off, setOff] = useState(false)
  // quicker while a read is under way, so it lands as soon as it is done
  const [quick, setQuick] = useState(false)
  const { data: b } = usePoll<BroughtT>(off ? null : KEY, api.brought, quick ? 1200 : 4000)
  useEffect(() => { setQuick(b?.status === 'reading') }, [b?.status])
  // sessions kept before their projects were: this computer's go in once more, behind
  const ungrouped = !!b?.sources?.some((x) => x.kind === 'sessions' && x.grouped === false)
  useEffect(() => { if (ungrouped) bringSessionsAgain() }, [ungrouped])
  // and when this computer's were counted before they were kept one by one (cannot be read yet)
  useSessionsAgain(b?.sources?.filter((x) => x.kind === 'sessions'))
  const [busy, setBusy] = useState<string | null>(null)
  const byId = useMemo(() => Object.fromEntries((b?.evidence ?? []).map((e) => [e.id, e])), [b])
  const reading = b?.status === 'reading'
  const shown = !off && !!b?.show && (reading || !!b.who || !!b.wants.length || !!b.files.length || !!b.sources?.length || !!b.left_out?.length)
  useEffect(() => { onShown?.(shown) }, [shown, onShown])
  if (!b || !shown) return null

  const act = async (key: string, work: () => Promise<BroughtT | void>) => {
    setBusy(key)
    try {
      const next = await work()
      if (next) mutate<BroughtT>(KEY, () => next)
      else refresh(KEY)
    } catch (e) { toast.error(e) } finally { setBusy(null) }
  }
  const start = (id: string) => act(id, async () => {
    bringNewSessions() // behind: the plan does not wait for it
    const r = await api.startWant(id)
    refresh('home'); refresh('projects')  // the plan is in Needs you, to accept or dismiss
    return r.brought
  })
  const say = (words: string) => act('who', async () => { await api.onboardingStep('guess', { say: words }) })
  const yes = () => act('who', async () => { await api.onboardingStep('guess', { who: 'yes' }) })
  const hide = () => { setOff(true); void act('hide', () => api.broughtMove({ hide: true })) }
  // a piece of what was brought is not relevant (or is again): read again behind, polled here
  const setRelevant = (id: string, name: string, relevant: boolean) => act(id, async () => {
    const next = await api.broughtRelevant(id, relevant)
    if (!relevant) toast.show(`Left out ${name}`, { action: { label: 'Put back', run: () => { void setRelevant(id, name, true) } } })
    return next
  })
  // a press on a guess only where there is more than one piece of work to tell apart
  const leave = (b.pieces ?? 0) > 1 ? (p: PieceRef) => { void setRelevant(p.id, p.name, false) } : undefined

  return (
    <Section title="From what you brought" mark="sparkle" tone="accent" testid="brought" busy={reading}
      control={<Button onClick={hide} testid="brought-hide">Put away</Button>}>
      {b.can_read && !reading && (
        <Row mark="sparkle" tone="accent" title="New to read" focused verb={{ label: 'Read', busy: busy === 'read', run: () => void act('read', api.readAgain), testid: 'brought-read' }} />
      )}
      {reading && !b.who && !b.wants.length && <Row state="running" title="Reading what you brought" testid="brought-wait" />}
      {b.who && <Who key={b.who.claim} who={b.who} busy={busy === 'who' || !!b.who.pieces?.some((p) => p.id === busy)} onYes={yes} onSay={say} onLeave={leave} />}
      {b.wants.map((w) => (
        <Want key={w.id} w={w} byId={byId} busy={busy === w.id || !!w.pieces?.some((p) => p.id === busy)} onLeave={leave}
          onStart={() => void start(w.id)} onAside={() => void act(w.id, () => api.broughtMove({ aside: w.id }))} />
      ))}
      {b.dropped.map((d) => <Row key={d.title} mark={null} title={`Dropped: ${d.title}`} facts={[d.why]} testid="onb-dropped" />)}
      {!b.who && !b.wants.length && !reading && b.files.map((f, i) => (
        <Row key={`${f.file}-${i}`} mark="file" title={f.file} facts={[f.fact]} testid="onb-fact-line" />
      ))}
      <BroughtList sources={b.sources ?? []} leftOut={b.left_out ?? []} busy={busy} onSet={(id, name, relevant) => { void setRelevant(id, name, relevant) }} />
    </Section>
  )
}

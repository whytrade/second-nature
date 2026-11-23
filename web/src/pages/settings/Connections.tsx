// Settings rows that tie it to the world: where it runs, said as what it means (the lead of
// Devices), and the channels it
// talks on besides this web app. A channel the server is not set up for is not shown (only
// the server's own setup turns it on). (The model: Model.tsx; tool servers and your agents'
// keys: Tools.tsx, Agents.tsx; folders on the server: Workspace.tsx.)
import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import type { ChannelInfo, Reach } from '../../api/types'
import { useToast } from '../../lib/toast'
import { mutate } from '../../lib/poll'
import { useReachFacts } from '../../components/DeviceCode'
import { Pick, Row, Sheet } from '../../kit'

const PLACES = [{ value: 'computer', label: 'Local' }, { value: 'network', label: 'LAN' }]
/** Where it runs, as the fact a person needs: who can open it. */
const SAID: Record<Reach['place'], string> = {
  computer: 'Only this computer can open it',
  network: 'Devices on this network can open it',
  server: 'It runs on a server',
}
const MARK: Record<Reach['place'], string> = { computer: 'lock', network: 'home', server: 'globe' }
const named = (url: string | null) => { try { return url ? new URL(url).hostname : null } catch { return null } }

/** Where it runs, as a choice: This computer / This network. Only for the owner at the
 *  computer it runs on, and only where the server can switch by itself (backend/reach.py);
 *  anywhere else nothing. A change shows on every row that says where it runs. */
export function ReachPick() {
  const r = useReachFacts()
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  if (!r?.can_change) return null
  const pick = async (v: string) => {
    if (busy || v === r.place) return
    setBusy(true)
    try { const now = await api.setReach(v as 'computer' | 'network'); mutate<Reach>('reach', () => now) } catch (e) { toast.error(e) } finally { setBusy(false) }
  }
  return <Pick options={PLACES} value={r.place} onChange={(v) => void pick(v)} disabled={busy} testid="reach" />
}

/** Where it runs, the lead of Devices: who can open it, in words (a server by its name),
 *  and for the one who may change it here, the choice. */
export function WhereLead() {
  const r = useReachFacts()
  if (!r) return <Row mark="lock" title={null} testid="where-it-runs" />
  return (
    <Row mark={MARK[r.place]} title={<span data-testid="reach-said">{r.can_change ? 'Runs on' : SAID[r.place]}</span>} testid="where-it-runs"
      facts={[r.place === 'server' ? named(r.open_at) : null]} open={r.can_change}>
      {r.can_change && <Sheet><ReachPick /></Sheet>}
    </Row>
  )
}

/** The channels besides this web app; null while asked. */
export function useChannels(): ChannelInfo[] | null {
  const [list, setList] = useState<ChannelInfo[] | null>(null)
  useEffect(() => {
    api.channels().then((r) => setList((Array.isArray(r?.channels) ? r.channels : []).filter((c) => c.key !== 'web'))).catch(() => setList([]))
  }, [])
  return list
}

/** Each channel in use or ready. */
export function ChannelRows({ list }: { list: ChannelInfo[] }) {
  return (
    <>
      {list.filter((c) => c.enabled || c.configured).map((c) => (
        <Row key={c.key} mark="message" title={c.name} facts={[c.enabled ? 'On' : 'Ready']} testid={`channel-${c.key}`} />
      ))}
    </>
  )
}

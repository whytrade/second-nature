// Settings → tool servers this workspace plugged in, from the kit: one row; opened, each server
// (its tools under it, each saying where it stands) and a server to link. Read-only tools run;
// every other tool stops for a person each run until that person confirms it may run freely
// (a confirmed prior). Everything a server says about itself is shown as text only.
import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import type { LinkedServer, LinkedServers, LinkedTool } from '../../api/types'
import { useSession } from '../../lib/session'
import { useToast } from '../../lib/toast'
import { Field, Row, Sheet } from '../../kit'

const STATE: Record<LinkedTool['state'], string> = {
  reads: 'Reads only, runs',
  asks: 'Asks each run',
  proposed: 'Asks each run; running freely is proposed',
  free: 'Runs freely, you confirmed',
  look: 'New or changed: asks until you look',
}

export function ToolsRow({ open, onOpen }: { open: boolean; onOpen: () => void }) {
  const toast = useToast()
  const owner = useSession().me?.user.role === 'owner'
  const [data, setData] = useState<LinkedServers | null>(null)
  const [unfolded, setUnfolded] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [form, setForm] = useState({ name: '', url: '', key: '' })
  useEffect(() => { api.linkedServers().then(setData).catch(() => setData({ servers: [], local_allowed: false })) }, [])
  const servers = data?.servers ?? []

  const act = async (id: string, run: () => Promise<LinkedServers>) => {
    setBusy(id)
    try { setData(await run()) } catch (err) { toast.error(err) } finally { setBusy(null) }
  }
  const link = () => {
    if (!form.name.trim() || !form.url.trim() || busy) return
    void act('new', async () => {
      const r = await api.linkServer({ name: form.name.trim(), url: form.url.trim(), key: form.key.trim() || undefined })
      setForm({ name: '', url: '', key: '' })
      return r
    })
  }

  return (
    <Row mark="plug" title="Tool servers" facts={[servers.map((s) => s.name).join(', ') || null]}
      open={open} onOpen={onOpen} testid="linked-tools">
      <Sheet
        show={servers.length > 0 && <>{servers.map((s) => (
          <Server key={s.id} s={s} owner={owner} busy={busy === s.id} open={unfolded === s.id} onOpen={() => setUnfolded((u) => (u === s.id ? null : s.id))}
            onAct={(run) => void act(s.id, run)} />
        ))}</>}
        verbs={owner ? [{ label: 'Link', run: link, busy: busy === 'new', disabled: !form.name.trim() || !form.url.trim(), testid: 'linked-add' }] : []}>
        {owner && <>
          <Field label="Name" value={form.name} onChange={(v) => setForm({ ...form, name: v })} testid="linked-name" />
          <Field label="Address" value={form.url} onChange={(v) => setForm({ ...form, url: v })} placeholder="https://…" testid="linked-url" />
          <Field label="Key" type="password" value={form.key} onChange={(v) => setForm({ ...form, key: v })} placeholder="If it needs one" onEnter={link} testid="linked-key" />
        </>}
      </Sheet>
    </Row>
  )
}

/** A server: its name, how many tools; opened, its tools and its two verbs. */
function Server({ s, owner, busy, open, onOpen, onAct }: {
  s: LinkedServer; owner: boolean; busy: boolean; open: boolean; onOpen: () => void; onAct: (run: () => Promise<LinkedServers>) => void
}) {
  const [tool, setTool] = useState<string | null>(null)
  return (
    <Row mark="plug" tone={s.status === 'error' ? 'red' : 'accent'} title={s.name} testid="linked-server"
      facts={[`${s.tools.length} tools`, s.status === 'error' ? 'No answer' : null]} open={open} onOpen={onOpen}>
      <Sheet
        show={<>{s.tools.map((t) => (
          <Row key={t.id} mark={null} title={t.name.slice(s.slug.length + 1)} facts={[STATE[t.state]]} testid="linked-tool" attrs={{ 'data-state': t.state }}
            verb={t.state === 'look' && owner ? { label: 'Seen', run: () => onAct(() => api.seenTool(s.id, t.id)), testid: 'linked-seen' } : undefined}
            open={tool === t.id} onOpen={() => setTool((x) => (x === t.id ? null : t.id))}>
            <Sheet text={t.description || 'No description.'} />
          </Row>
        ))}</>}
        text={s.status === 'error' ? s.last_error : null}
        verbs={owner ? [
          { label: 'Refresh', run: () => onAct(() => api.refreshServer(s.id)), busy, testid: 'linked-refresh' },
          { label: 'Unlink', run: () => onAct(() => api.unlinkServer(s.id)), busy, testid: 'linked-unlink' },
        ] : []} />
    </Row>
  )
}

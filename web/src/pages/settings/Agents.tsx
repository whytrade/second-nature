// Settings → your agents, from the kit: named keys that let your own outside agent use this
// workspace's tools. One row; opened, each key (Revoke) and one more by name. A key is shown
// once, when it is made, with the settings most agents take (the address is in them).
import { useEffect, useState } from 'react'
import { api } from '../../api/client'
import type { AccessKey } from '../../api/types'
import { ago } from '../../lib/format'
import { copyText } from '../../lib/clipboard'
import { useToast } from '../../lib/toast'
import { Field, Pick, Row, Sheet } from '../../kit'

const SCOPE: Record<AccessKey['scope'], string> = { read: 'Read', read_write: 'Read + write' }

export function AgentsRow({ open, onOpen }: { open: boolean; onOpen: () => void }) {
  const toast = useToast()
  const [keys, setKeys] = useState<AccessKey[] | null>(null)
  const [name, setName] = useState('')
  const [scope, setScope] = useState<AccessKey['scope']>('read')
  const [busy, setBusy] = useState(false)
  // The one time a key is visible: right after it is made, until it is put away.
  const [made, setMade] = useState<{ id: string; secret: string } | null>(null)
  const [copied, setCopied] = useState(false)
  useEffect(() => { api.accessKeys().then((r) => setKeys(r.keys)).catch(() => setKeys([])) }, [])
  useEffect(() => { if (!open) setMade(null) }, [open])
  const address = `${window.location.origin}/api/mcp`
  // what most agents take as their tool-server settings (the key shown once, inside it)
  const config = (secret: string) => JSON.stringify({ mcpServers: { workspace: { type: 'http', url: address, headers: { Authorization: `Bearer ${secret}` } } } }, null, 2)

  const create = async () => {
    if (!name.trim() || busy) return
    setBusy(true)
    try {
      const r = await api.createAccessKey({ name: name.trim(), scope })
      setKeys((k) => [...(k ?? []), r.key])
      setMade({ id: r.key.id, secret: r.secret })
      setName(''); setCopied(false)
    } catch (err) { toast.error(err) } finally { setBusy(false) }
  }
  const revoke = async (id: string) => {
    try {
      const r = await api.revokeAccessKey(id)
      setKeys(r.keys)
      if (made?.id === id) setMade(null)
    } catch (err) { toast.error(err) }
  }
  const list = keys ?? []

  return (
    <Row mark="key" title="Connect an agent" facts={[list.map((k) => k.name).join(', ') || null]} open={open} onOpen={onOpen} testid="agents">
      <Sheet
        show={list.length > 0 && <>{list.map((k) => (
          <Row key={k.id} mark="key" tone={k.scope === 'read_write' ? 'amber' : 'graphite'} title={k.name} testid="agent-key"
            facts={[SCOPE[k.scope], k.last_used_at ? `Used ${ago(k.last_used_at)}` : 'Not used yet']}
            verb={{ label: 'Revoke', run: () => void revoke(k.id), testid: 'agent-revoke' }} />
        ))}</>}
        details={made ? [
          { label: 'Key', value: made.secret, testid: 'agent-secret' },
          { label: 'Shown', value: 'Once' },
        ] : undefined}
        verbs={made
          ? [{ label: copied ? 'Copied' : 'Copy settings', run: () => setCopied(copyText(config(made.secret))), testid: 'agent-config' }, { label: 'Done', run: () => setMade(null) }]
          : [{ label: 'Create key', run: () => void create(), busy, disabled: !name.trim(), testid: 'agent-create' }]}>
        {!made && <>
          <Field label="Name" value={name} onChange={setName} onEnter={() => void create()} testid="agent-name" />
          <Pick label="Can" value={scope} onChange={(v) => setScope(v as AccessKey['scope'])} testid="agent-scope"
            options={(Object.keys(SCOPE) as AccessKey['scope'][]).map((s) => ({ value: s, label: SCOPE[s] }))} />
        </>}
      </Sheet>
    </Row>
  )
}

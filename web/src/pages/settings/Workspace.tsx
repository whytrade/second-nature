// Settings → folders on this server, linked read-only (the owner, when the server allows it):
// one row; opened, each linked folder with Unlink, and a path to look at, then Link.
import { useState } from 'react'
import { api } from '../../api/client'
import type { ScanResult, WorkspaceInfo } from '../../api/types'
import { refresh, usePoll } from '../../lib/poll'
import { useSession } from '../../lib/session'
import { useToast } from '../../lib/toast'
import { bytes, pluralize } from '../../lib/format'
import { Field, Row, Sheet } from '../../kit'

/** The folders on this server (the owner's to see); null while asked or for a member. */
export function useFolders(): WorkspaceInfo | null {
  const owner = useSession().me?.user.role === 'owner'
  return usePoll<WorkspaceInfo>(owner ? 'workspace' : null, api.workspace, 20000).data ?? null
}

/** When the server allows them (otherwise not shown). */
export function FoldersRow({ ws, open, onOpen }: { ws: WorkspaceInfo; open: boolean; onOpen: () => void }) {
  const toast = useToast()
  const [path, setPath] = useState('')
  const [scan, setScan] = useState<ScanResult | null>(null)
  const [busy, setBusy] = useState(false)
  const look = async () => {
    if (!path.trim() || busy) return
    setBusy(true)
    try { setScan(await api.workspaceScan(path.trim())) } catch (e) { toast.error(e); setScan(null) } finally { setBusy(false) }
  }
  const link = async () => {
    if (!scan) return
    setBusy(true)
    try { await api.workspaceLink([scan.path]); setScan(null); setPath(''); toast.show('Linked') } catch (e) { toast.error(e) } finally { setBusy(false); refresh('workspace') }
  }
  const unlink = async (p: string) => {
    try { await api.workspaceUnlink(p) } catch (e) { toast.error(e) } finally { refresh('workspace') }
  }
  return (
    <Row mark="folder" title="Server folders" facts={[ws.linked.length ? pluralize(ws.linked.length, 'linked', 'linked') : 'None']}
      open={open} onOpen={onOpen} testid="server-folders">
      <Sheet
        show={ws.linked.length > 0 && <>{ws.linked.map((l) => (
          <Row key={l.path} mark="folder" title={l.name} facts={[l.exists ? null : 'Missing']} testid="linked-folder"
            verb={{ label: 'Unlink', run: () => void unlink(l.path) }} />
        ))}</>}
        details={scan ? [{ label: scan.name, value: `${scan.truncated ? `${scan.total_files}+` : scan.total_files} files · ${bytes(scan.total_bytes)}` }] : undefined}
        verbs={scan ? [{ label: 'Link', run: () => void link(), busy, testid: 'folder-link' }, { label: 'Cancel', run: () => setScan(null) }]
          : [{ label: 'Look', run: () => void look(), busy, disabled: !path.trim(), testid: 'folder-scan' }]}>
        <Field value={path} onChange={(v) => { setPath(v); setScan(null) }} onEnter={() => void look()} placeholder="Path on the server" testid="folder-path" />
      </Sheet>
    </Row>
  )
}

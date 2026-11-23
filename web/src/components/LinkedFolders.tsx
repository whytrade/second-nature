// Files → a folder on another computer. It cannot be dropped: it is linked once here by a
// name, and a small client running there keeps it in step (its files come in, not what it
// leaves out: hidden, dependency and build folders, its .gitignore; past its limit the most
// relevant; results accepted in review go back into one subfolder there). The two lines to
// run on that computer are shown once, when it is linked. Its row, like every source's, is
// built by the smart drop (pages/intake/SmartDrop.tsx) and shown in its project's folder.
import { useEffect, useState } from 'react'
import { api, type ProjectSummary } from '../api/client'
import type { FolderLink } from '../api/types'
import { refresh } from '../lib/poll'
import { agoLong, clock } from '../lib/format'
import { copyText } from '../lib/clipboard'
import { useToast } from '../lib/toast'
import { Field, Pick, Row, Sheet } from '../kit'

type Os = 'unix' | 'windows'
const OS = [{ value: 'unix', label: 'Mac or Linux' }, { value: 'windows', label: 'Windows' }]
const SCRIPT = '.folder-link.py' // hidden, so the client never sends itself

/** Fetch the client from this host, then start it on the folder it is run in. */
export function runLines(host: string, token: string, os: Os): [string, string] {
  const url = `${host}/api/folder-links/client.py`
  return os === 'windows'
    ? [`curl.exe -fsSL ${url} -o ${SCRIPT}`, `py ${SCRIPT} ${host} ${token} .`]
    : [`curl -fsSL ${url} -o ${SCRIPT}`, `python3 ${SCRIPT} ${host} ${token} .`]
}

function since(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  return d.toDateString() === new Date().toDateString() ? clock(iso) : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

/** A source's standing, in a few words. */
export function stateLabel(l: FolderLink): string {
  if (l.state === 'in_step') {
    const a = agoLong(l.in_step_at)
    return a === 'just now' ? 'In step' : `In step ${a} ago`
  }
  if (l.state === 'failed') return l.failure || 'Couldn’t pull it'
  if (l.state === 'catching_up') return 'Catching up'
  if (l.state === 'away') return `Not seen since ${since(l.last_seen_at)}`
  return 'Not seen yet'
}

/** Link a folder on another computer: one row that opens to its name (and the project it
 *  feeds), then to the two lines to run there, once (until the screen is left). */
export default function AnotherComputer() {
  const toast = useToast()
  const [open, setOpen] = useState(false)
  const [name, setName] = useState('')
  const [project, setProject] = useState('')
  const [projects, setProjects] = useState<ProjectSummary[]>([])
  const [busy, setBusy] = useState(false)
  // The one time the token is visible: right after linking, until this screen is left.
  const [made, setMade] = useState<{ token: string; host: string } | null>(null)
  const [os, setOs] = useState<Os>('unix')

  useEffect(() => {
    if (!open) return
    api.projects().then((r) => setProjects(r.projects.filter((p) => !p.is_inbox && p.status === 'active'))).catch(() => setProjects([]))
  }, [open])

  const link = async () => {
    if (!name.trim() || busy) return
    setBusy(true)
    try {
      const r = await api.linkFolder({ name: name.trim(), ...(project ? { project_id: project } : {}) })
      setMade(r.token ? { token: r.token, host: r.host } : null)
      setName(''); setProject('')
      refresh('folder-links')
    } catch (err) { toast.error(err) } finally { setBusy(false) }
  }

  const lines = made ? runLines(made.host, made.token, os) : null
  return (
    <Row mark="laptop" title="A folder on another computer" testid="folder-link-another" open={open} onOpen={() => setOpen((o) => !o)}>
      {lines ? (
        <Sheet testid="folder-link-once"
          details={[{ label: 'Fetch', value: lines[0], testid: 'folder-link-fetch' }, { label: 'Start', value: lines[1], testid: 'folder-link-start' }]}
          text="Run both inside that folder. Shown once."
          verbs={[{ label: 'Copy', testid: 'folder-link-copy', run: () => { if (copyText(lines.join('\n'))) toast.show('Copied') } }]}>
          <Pick options={OS} value={os} onChange={(v) => setOs(v as Os)} testid="folder-link-os" />
        </Sheet>
      ) : (
        <Sheet verbs={[{ label: 'Link', run: () => { void link() }, busy, disabled: !name.trim(), testid: 'folder-link-create' }]}>
          <Field value={name} onChange={setName} placeholder="Folder name" onEnter={() => { void link() }} testid="folder-link-name" />
          {projects.length > 0 && (
            <Pick options={[{ value: '', label: 'Workspace' }, ...projects.map((p) => ({ value: p.id, label: p.name }))]} value={project}
              onChange={setProject} testid="folder-link-project" />
          )}
        </Sheet>
      )}
    </Row>
  )
}

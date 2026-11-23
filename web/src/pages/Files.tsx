// Files, from the kit (web/src/kit): what is stored, by folder and by computer: the inbox,
// agent sessions by computer (this one first, with its one press), then each project. Each folder
// shows its newest files; the rest are one row. A file opens in place as itself (a picture,
// a video that plays, a page, a table), with Open and the project it is in. A session opens
// in place to be read (intake/Kept.tsx). Drop anything anywhere on the page; Add offers the
// pickers (intake/SmartDrop.tsx), and what came in on this visit is listed in the inbox.
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { api, type ProjectSummary } from '../api/client'
import type { FileTreeNode, SessionComputer, StoredFile, StoredFiles } from '../api/types'
import { refresh, usePoll } from '../lib/poll'
import { useToast } from '../lib/toast'
import { ago, bytes } from '../lib/format'
import { bringNewSessions } from '../lib/app'
import { Button, Page, Pick, Row, Section, Sheet, type Detail, type Verb } from '../kit'
import { Result } from '../kit/forms/Result'
import { BringAgain, BringIn, Computer, WHICH_FOLDER, dayOf, machineOf, useBring, useSessionsAgain, useThisComputer, type Here } from './intake/Kept'
import { KIND_GLASS, useSmartDrop } from './intake/SmartDrop'

/** A folder shows its first few, in the order the API keeps (made before brought, newest first); the rest are one row. */
const CAP = 5
const PAGE = 200

export default function Files() {
  useEffect(() => { bringNewSessions() }, []) // the place that shows what was brought, opened
  const [params, setParams] = useSearchParams()
  // Home's Add opens it (?add=1)
  const [adding, setAdding] = useState(() => params.get('add') === '1')
  const { data: top, error } = usePoll<StoredFiles>('files:tree', () => api.storedFiles({ limit: 1 }), 10000)
  const { data: kept } = usePoll<{ computers: SessionComputer[] }>('agent-sessions', api.agentSessionsKept, 10000)
  const computers = kept?.computers ?? []
  useSessionsAgain(computers) // this computer's, counted before they were kept: once more, behind
  const here = useThisComputer()
  const [projects, setProjects] = useState<ProjectSummary[]>([])
  useEffect(() => { api.projects().then((r) => setProjects(r.projects.filter((p) => p.status === 'active'))).catch(() => setProjects([])) }, [])
  // nothing brought yet: the ways in are open
  const nothing = !!top && top.total_files === 0 && !computers.length
  const drop = useSmartDrop({ place: 'files', open: adding || nothing, onOpen: () => setAdding(true) })

  const tree = top?.tree ?? []
  const inbox = tree.find((n) => n.kind === 'inbox')
  const mine = here && here.how !== 'browser' ? computers.find((c) => c.key === here.key) : undefined
  // a source (a linked folder, a repository) is in its project's folder; the workspace's, or
  // one whose project has no folder yet, in the inbox
  const shownFor = new Set(tree.filter((n) => n !== inbox && n.project_id).map((n) => n.project_id))

  // A folder or a computer asked for by address (?in=…, ?s=…, from Home's rows): scrolled to.
  const want = params.get('s') ?? params.get('in')
  useEffect(() => {
    if (!want || !top || !here || !kept) return
    const s = params.get('s')
    const c = s ? (s === '*' ? computers[0] : computers.find((x) => x.key === s)) : undefined
    const title = s ? (c ? (c === mine && here.how !== 'browser' ? here.name : machineOf(c.name)) : null)
      : tree.find((n) => want.startsWith(n.prefix))?.name ?? 'Inbox'
    if (title) window.setTimeout(() => [...document.querySelectorAll('section')].find((el) => el.getAttribute('aria-label') === title)
      ?.scrollIntoView({ block: 'start', behavior: 'smooth' }), 80)
    setParams((prev) => { const q = new URLSearchParams(prev); for (const k of ['s', 'in', 'g']) q.delete(k); return q }, { replace: true })
  }, [want, top, here, kept]) // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <Page title="Files" onFiles={drop.take} testid="files-page">
      {error && !top && <p className="k-empty">Files could not load.</p>}
      <Folder node={inbox} title={inbox?.name ?? 'Inbox'} mark="inbox" projects={projects} testid="drop-list"
        control={!nothing && <Button pressed={adding} onClick={() => setAdding((a) => !a)} testid="files-add">Add</Button>}>
        {drop.ways}
        {drop.sources((p) => !p || !shownFor.has(p))}
        {drop.rows}
      </Folder>
      {here && <ThisComputer here={here} c={mine} />}
      {here && computers.filter((c) => c !== mine).map((c) => <Computer key={c.key} c={c} title={machineOf(c.name)} control={<BringAgain c={c} />} />)}
      {tree.filter((n) => n !== inbox).map((n) => (
        <Folder key={n.prefix} node={n} title={n.name} mark="folder" projects={projects}>
          {n.project_id ? drop.sources((p) => p === n.project_id) : null}
        </Folder>
      ))}
    </Page>
  )
}

/** This computer: its sessions, once brought, and the press that brings them. */
function ThisComputer({ here, c }: { here: Here; c?: SessionComputer }) {
  const b = useBring(here)
  const browser = here.how === 'browser'
  return <Computer c={c} title={browser ? 'This computer' : here.name} control={<BringIn b={b} here={here} />} empty={browser ? WHICH_FOLDER : undefined} />
}

/** One folder: its newest files, each opening in place; the rest one row away. */
function Folder({ node, title, mark, control, projects, testid = 'files-folder', children }: {
  node?: FileTreeNode; title: string; mark: string; control?: ReactNode; projects: ProjectSummary[]; testid?: string; children?: ReactNode
}) {
  const [limit, setLimit] = useState(CAP)
  const prefix = node?.prefix ?? null
  const { data } = usePoll<StoredFiles>(prefix ? `files:${prefix}:${limit}` : null,
    () => api.storedFiles({ prefix: prefix!, limit }), 10000)
  // the last answer stays on screen while more load
  const last = useRef<StoredFiles | undefined>(undefined)
  if (data) last.current = data
  const shown = data ?? last.current
  const [open, setOpen] = useState<string | null>(null)
  const files = shown?.files ?? []
  const more = (shown?.total ?? 0) - files.length
  const at = node?.project_id ?? projects.find((p) => p.is_inbox)?.id ?? null
  return (
    <Section title={title} mark={mark} count={node?.files} control={control || undefined} testid={testid}>
      {children}
      {files.map((f) => (
        <FileRow key={f.artifact_id} f={f} base={prefix ?? ''} at={at} projects={projects}
          open={open === f.artifact_id} onOpen={() => setOpen((o) => (o === f.artifact_id ? null : f.artifact_id))} />
      ))}
      {more > 0 && <Row mark={null} title={`${more} more`} testid="files-more" onOpen={() => setLimit((n) => (n < PAGE ? PAGE : n + PAGE))} />}
    </Section>
  )
}

/** A picture or a video is its own mark: the picture, or the video's own first frame. */
function thumb(f: StoredFile) {
  if (!f.url || !f.mime) return null
  if (f.mime.startsWith('image/')) return <img src={f.url} alt="" loading="lazy" />
  if (f.mime.startsWith('video/')) return <video src={`${f.url}#t=0.5`} preload="metadata" muted playsInline tabIndex={-1} />
  return null
}

/** When a file was brought, as a person says it: today, yesterday, or the day. */
function broughtOn(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(iso), now = new Date()
  const days = Math.round((new Date(now.toDateString()).getTime() - new Date(d.toDateString()).getTime()) / 86400000)
  return days === 0 ? 'Today' : days === 1 ? 'Yesterday' : dayOf(iso)
}

/** The folder a file sits in, inside the one shown (nothing said twice); in the inbox, the
 *  day it came in is left out: it sits in the folder it was brought in. */
function within(f: StoredFile, base: string): string {
  const dir = f.path.slice(0, f.path.length - f.name.length).replace(/\/$/, '')
  const root = base.replace(/\/$/, '')
  const rest = dir.startsWith(root) ? dir.slice(root.length).replace(/^\//, '') : dir
  return rest.replace(/^\d{4}-\d{2}-\d{2}(\/|$)/, '')
}

/** A file: its name, where in the folder, when. Opened: the file as itself, where it came
 *  from, Open (the file whole), its task, and the project it is in (a pick moves it). */
function FileRow({ f, base, at, projects, open, onOpen }: {
  f: StoredFile; base: string; at: string | null; projects: ProjectSummary[]; open: boolean; onOpen: () => void
}) {
  const nav = useNavigate()
  const toast = useToast()
  const [moving, setMoving] = useState(false)
  const move = async (to: string) => {
    if (to === at || moving) return
    const target = projects.find((p) => p.id === to)
    setMoving(true)
    try {
      await api.moveFiles([f.artifact_id], target?.is_inbox ? null : to)
      toast.show(`Moved to ${target?.name ?? 'Inbox'}`)
      refresh(/^files:/)
    } catch (e) { toast.error(e) } finally { setMoving(false) }
  }
  const details = ([
    f.origin === 'produced' && f.task_ref ? { label: 'Made by', value: f.task_ref } : null,
    f.derived_from_name ? { label: 'Made from', value: f.derived_from_name, testid: 'file-source' } : null,
    f.origin === 'dropped' ? { label: 'Brought', value: broughtOn(f.created_at) } : null,
    f.origin === 'linked' ? { label: 'From', value: f.gone ? 'Gone from its linked folder' : 'A linked folder' } : null,
    f.bytes != null ? { label: 'Size', value: bytes(f.bytes) } : null,
  ] as (Detail | null)[]).filter((d): d is Detail => !!d)
  const verbs: Verb[] = [
    { label: 'Open', run: () => { window.open(`${f.url}?inline=1`, '_blank', 'noopener') }, testid: 'file-open' },
    ...(f.task_id ? [{ label: 'Open task', run: () => nav(`/?task=${encodeURIComponent(f.task_id!)}`), testid: 'file-task' }] : []),
  ]
  return (
    <Row mark={thumb(f) ?? KIND_GLASS[f.kind] ?? 'file'} title={f.name} facts={[within(f, base), ago(f.modified_at ?? f.created_at)]} open={open} onOpen={onOpen} testid="file-row"
      attrs={{ 'data-file': f.artifact_id, 'data-origin': f.origin ?? '' }}>
      <Sheet show={<Result files={[{ id: f.artifact_id, title: f.name, mime: f.mime, url: f.url }]} />} details={details} verbs={verbs}>
        {projects.length > 1 && at && (
          <Pick label="Project" options={projects.map((p) => ({ value: p.id, label: p.name }))} value={at} disabled={moving}
            onChange={(v) => { void move(v) }} testid="files-move" />
        )}
      </Sheet>
    </Row>
  )
}

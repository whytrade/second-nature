// Smart drop: the one way of bringing work in, on Home and Files.
// Drop or paste anything, anywhere on the page; nothing to choose:
// * files, folders and zips come in as files (a zip is unpacked by the host);
// * a folder that is a git repository with a remote becomes a source the host pulls and
//   keeps current. Where it cannot (no remote, not the owner, no git on the host, the pull
//   fails) the folder's files come in as a copy instead, with nothing asked;
// * repository addresses, dragged from a browser or pasted (one or many, split by commas,
//   spaces or lines; a repository's web page counts), each become a source;
// * a chat export (a conversations file, or the zip it came in) is read as one and never
//   stored. When a summary would leave this machine now, its row asks first;
// * a folder holding agent sessions, from any computer (a home folder, an agent's
//   dot-folder, its projects or sessions folder: sessions.ts), is read as them the same way:
//   only the session files are sent (each its opening part), nothing else in it comes in,
//   and each computer is its own row, named by the host.
// Text pasted into a field is never looked at.
// Opened (`open`), its ways in are kit Rows inside the page's Section: the pickers (files, a
// folder) and, on Home, this computer's agent sessions (one press); on Files, a folder on
// another computer. Everything brought is a kit Row: what it is (its mark), its name, a fact
// or two, its state, one verb.
// Whatever comes in is read on the server behind it (uploads and repositories by
// themselves, a chat export and agent sessions by their own call); what that yields lands
// on Home, so nothing here waits on it. Bringing the same thing again keeps it once and its
// row says so ("Already here"); agent sessions brought again add only what is new. On Home,
// a row that landed opens where it is now (Files).
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, ApiError } from '../../api/client'
import type { AgentSessions, ChatExport, FileKind, FolderLink, FolderLinks, HistoryRead, IntakeFile, SessionsAdded } from '../../api/types'
import { mutate, refresh, usePoll } from '../../lib/poll'
import { useToast } from '../../lib/toast'
import { bytes, pluralize } from '../../lib/format'
import type { GlassName } from '../../components/glass/Glass'
import AnotherComputer, { stateLabel } from '../../components/LinkedFolders'
import { Row, type State, type Verb } from '../../kit'
import { canPickFolder, entriesOf, fromInputWalked, keepPath, kindOf, leftOutLine, pickFolderWalked, walkDrop, type Picked, type Repo, type Walked } from './files'
import { isChatExport } from './sense'
import { sessionTexts, type Sessions } from './sessions'
import { WHICH_FOLDER, useBring, useThisComputer } from './Kept'

export const KIND_GLASS: Record<FileKind, GlassName> = {
  video: 'video', audio: 'music', image: 'image', doc: 'file', data: 'chart', slides: 'megaphone',
  code: 'terminal', edit: 'clapperboard', archive: 'cube', other: 'file',
}

/** What a row is doing, in a word. */
type Doing = 'walk' | 'send' | 'pull' | 'read'
const DOING: Record<Doing, string> = { walk: 'Looking', send: 'Coming in', pull: 'Pulling', read: 'Reading' }

/** One thing brought, as its row shows it. */
type Drop = {
  key: string; kind: string; icon: GlassName; name: string
  much?: string; doing?: Doing; progress?: number | null
  /** where it stands when nothing is happening ("Already here", a source's standing) */ state?: string
  line?: string; failed?: boolean; extra?: string
  verb?: Verb
  /** where it is now: a press on the row goes there */ open?: () => void
  testid?: string; stateTestid?: string
  /** a folder linked on another computer: that computer */ device?: string
  /** a source: the project it feeds (Files shows its row there) */ project?: string | null
}

/** A brought thing as a kit Row: mark, name, a fact or two, one verb. */
function DropRow({ r }: { r: Drop }) {
  const state: State = r.doing ? 'running' : r.failed ? 'failed' : 'idle'
  const facts = [
    r.doing ? (r.progress != null ? `${DOING[r.doing]} ${Math.round(r.progress * 100)}%` : DOING[r.doing]) : null,
    r.line ? <span data-testid="drop-line">{r.line}</span> : null,
    r.much ? <span data-testid="drop-much">{r.much}</span> : null,
    r.state && !r.doing ? <span data-testid={r.stateTestid ?? 'drop-state'}>{r.state}</span> : null,
    r.device ? <span data-testid="folder-link-device">{r.device}</span> : null,
    r.extra ?? null,
  ].filter(Boolean)
  return (
    <Row mark={r.icon} state={state} title={<span data-testid="drop-name">{r.name}</span>} facts={facts} verb={r.verb}
      onOpen={r.open && !r.verb && !r.doing ? r.open : undefined} testid={r.testid ?? 'drop-item'}
      attrs={{ 'data-kind': r.kind, 'data-state': r.doing ?? (r.failed ? 'failed' : 'in') }} />
  )
}

type Pending = { key: string; kind: string; icon: GlassName; name: string; much?: string; doing?: Doing; progress?: number | null; line?: string; failed?: boolean }
type Chat = { name: string; state: 'held' | 'reading' | 'read' | 'failed'; file?: File; count?: number; line?: string }
/** Agent sessions found in a dropped folder, on their way: held (its row asks first), reading, or failed. */
type Found = { key: string; state: 'held' | 'reading' | 'failed'; found: Sessions; line?: string }
type Hist = ChatExport | AgentSessions

const LOOSE_ROWS = 4
/** The same thing brought again: kept once, and its row says so. */
export const ALREADY = 'Already here'
/** What a drop of agent sessions did, in a few words: the line on its row, or "Already here". */
function sessionsSaid(total: number, a?: SessionsAdded | null): { line?: string; state?: string } {
  if (!a) return {}
  const fresh = a.new + a.grown
  if (!fresh) return { state: ALREADY }
  const said = [fresh < total ? `${fresh} new` : '', a.again ? `${a.again} already here` : ''].filter(Boolean)
  return said.length ? { line: said.join(', ') } : {}
}
const stateWhile = (l: FolderLink) => (l.kind === 'git' && (l.state === 'catching_up' || l.state === 'new')) || (l.kind !== 'git' && l.state === 'catching_up')
const nothingLeaves = (h: Hist | null) => !h?.where || h.where === 'unset' || h.where === 'built_in'

/** A drop's name: its first thing, and how many more. */
function named(names: string[]): string {
  return names.length > 1 ? `${names[0]} +${names.length - 1}` : names[0] ?? ''
}

/** The smart drop, for a page that places its parts in its own Section: `ways` (its ways in,
 *  when open), `rows` (what was brought), `sources` (Files: the sources a folder holds) and
 *  `take` for a kit Page's `onFiles`. The page itself still takes a paste or a dropped
 *  address anywhere. `place`: on Home its list holds only what came in on this visit. */
export function useSmartDrop({ place, open = true, onOpen }: {
  place: 'files' | 'home'
  /** the ways in show only when open (the list always) */ open?: boolean
  /** Something dragged over the page, or a repository pasted: open it. */ onOpen?: () => void
}) {
  const toast = useToast()
  const nav = useNavigate()
  /** where a row that landed is now: Files, from Home */
  const goTo = (to: string) => (place === 'home' ? () => nav(to) : undefined)

  // Sources (repositories; on Files also folders on other computers). Quicker while one comes in.
  const { data: linkData } = usePoll<FolderLinks>('folder-links', () => api.folderLinks(), 10000)
  const linkNow = useRef<FolderLinks | undefined>(linkData)
  linkNow.current = linkData
  // Home lists only the sources added while it is open (the rest are on Files), and one
  // brought again (its row says it is already here).
  const before = useRef<Set<string> | null>(null)
  if (place === 'home' && linkData && !before.current) before.current = new Set(linkData.links.map((l) => l.id))
  const [again, setAgain] = useState<Set<string>>(new Set())
  // one taken back leaves its list at the press (a second press never reaches it)
  const [gone, setGone] = useState<Set<string>>(new Set())
  const links = useMemo(() => (linkData?.links ?? []).filter((l) => !gone.has(l.id) && (!before.current?.has(l.id) || again.has(l.id))),
    [linkData, again, gone])
  const pulling = links.some(stateWhile)
  useEffect(() => {
    if (!pulling) return
    const t = window.setInterval(() => refresh('folder-links'), 1500)
    return () => window.clearInterval(t)
  }, [pulling])
  const known = async () => linkNow.current ?? api.folderLinks().catch(() => undefined)
  const addLinks = (got: FolderLink[], added: string[]) => {
    const was = got.filter((l) => !added.includes(l.id)).map((l) => l.id)
    if (was.length) setAgain((x) => new Set([...x, ...was]))
    mutate<FolderLinks>('folder-links', (d) => ({ ...d, links: [...d.links.filter((x) => !got.some((g) => g.id === x.id)), ...got] }))
    refresh('folder-links')
  }
  const unlink = (id: string) => {
    setGone((x) => new Set([...x, id]))
    void api.unlinkFolder(id).then(() => refresh('folder-links')).catch((e) => {
      setGone((x) => new Set([...x].filter((y) => y !== id)))
      toast.error(e)
    })
  }

  // Uploads: one batch for the whole visit.
  const [files, setFiles] = useState<IntakeFile[]>([])
  const batchNow = useRef<string | undefined>(undefined)
  const [notes, setNotes] = useState<Record<string, string>>({})
  const [pending, setPending] = useState<Pending[]>([])
  const n = useRef(0)
  const queue = useRef<Promise<unknown>>(Promise.resolve())
  const put = (p: Omit<Pending, 'key'>) => { const key = `p${++n.current}`; setPending((x) => [...x, { ...p, key }]); return key }
  const patch = (key: string, p: Partial<Pending>) => setPending((x) => x.map((y) => (y.key === key ? { ...y, ...p } : y)))
  const drop = (key: string) => setPending((x) => x.filter((y) => y.key !== key))

  const send = (picked: Picked[]) => {
    if (!picked.length) return
    const tops = [...new Set(picked.map((p) => p.path.split('/')[0]))]
    const folder = picked.some((p) => p.path.includes('/'))
    const key = put({ kind: folder ? 'folder' : 'file', icon: folder ? 'folder' : KIND_GLASS[kindOf(picked[0].path)], name: named(tops),
      much: pluralize(picked.length, 'file'), doing: 'send', progress: 0 })
    queue.current = queue.current.then(async () => {
      try {
        const r = await api.upload(picked, batchNow.current, (d, t) => patch(key, { progress: t ? d / t : null }))
        batchNow.current = r.batch
        // the same file brought again is the same file: listed once, and said to be already here
        setFiles((f) => {
          const got = new Set(r.files.map((x) => x.artifact_id))
          return [...f.map((y) => (got.has(y.artifact_id) ? { ...y, again: true } : y)), ...r.files.filter((x) => !f.some((y) => y.artifact_id === x.artifact_id))]
        })
        const left = leftOutLine(r)
        if (left) setNotes((x) => ({ ...x, [tops[0]]: left }))
        drop(key)
        refresh(/^files:/); refresh('brought')
      } catch (e) { patch(key, { doing: undefined, progress: null, failed: true, line: (e as Error).message }) }
    })
  }

  const sendNow = useRef(send)
  sendNow.current = send

  // A repository folder: its remote becomes a source; its files come in only if it cannot be pulled.
  const watch = useRef(new Map<string, { files: () => Promise<Picked[]>; added: boolean }>())
  const repo = async (r: Repo) => {
    const key = put({ kind: 'repo', icon: 'branch', name: r.name, doing: 'walk' })
    try {
      const f = await api.foundRepos({ config: r.config })
      const link = f.links[0]
      if (!link) { drop(key); send(await r.files()); return }
      watch.current.set(link.id, { files: r.files, added: f.added.includes(link.id) })
      addLinks(f.links, f.added)
      drop(key)
    } catch { drop(key); send(await r.files()) }
  }
  useEffect(() => {
    for (const [id, w] of watch.current) {
      const l = links.find((x) => x.id === id)
      if (!l || l.state === 'in_step') { if (l) watch.current.delete(id); continue }
      if (l.state !== 'failed') continue
      watch.current.delete(id)
      void (async () => {
        if (w.added) { try { await api.unlinkFolder(id) } catch { /* it stays, saying why */ } refresh('folder-links') }
        sendNow.current(await w.files())
      })()
    }
  }, [links])

  // A chat export: read at once when nothing leaves this machine now; otherwise its row asks.
  const [hist, setHist] = useState<Hist | null>(null)
  const [chat, setChat] = useState<Chat | null>(null)
  const readChat = async (file: File) => {
    setChat({ name: file.name, state: 'reading' })
    try {
      const r = await api.addChatExport(file)
      setHist(r)
      setChat({ name: file.name, state: 'read', count: r.read?.conversations })
      refresh('brought')
    } catch (e) {
      // not one after all: an ordinary file
      if (e instanceof ApiError && e.status === 422) { setChat(null); send([{ file, path: file.name }]) }
      else setChat({ name: file.name, state: 'failed', line: (e as Error).message })
    }
  }
  /** Where a summary goes, asked once. */
  const histNow = async (): Promise<Hist | null> => {
    if (hist) return hist
    try { const h = await api.chatExport(); setHist(h); return h } catch { return null }
  }
  const takeChat = async (file: File) => {
    const h = await histNow()
    if (h && !nothingLeaves(h)) setChat({ name: file.name, state: 'held', file, line: h.consent })
    else await readChat(file)
  }

  // Agent sessions from this computer, on Home: one press for where the page runs (the
  // server reads its own; the desktop app reads them; a browser picks the folder). Files
  // has its own press, on this computer's section.
  const pc = useThisComputer()
  const bring = useBring(place === 'home' ? pc : null)

  // Agent sessions in a dropped folder, from any computer: the same rule as a chat export.
  const [found, setFound] = useState<Found[]>([])
  // read here, by computer (what it holds now, and what this drop did)
  const [foundRead, setFoundRead] = useState<Record<string, { read: HistoryRead; key?: string; added?: SessionsAdded | null }>>({})
  const patchFound = (key: string, p: Partial<Found>) => setFound((x) => x.map((y) => (y.key === key ? { ...y, ...p } : y)))
  const dropFound = (key: string) => setFound((x) => x.filter((y) => y.key !== key))
  const readFound = async (key: string, s: Sessions) => {
    patchFound(key, { state: 'reading', line: undefined })
    try {
      const r = await api.addAgentSessions(await sessionTexts(s.files))
      setHist(r)
      if (r.read) { const got = { read: r.read, key: r.key, added: r.added }; setFoundRead((x) => ({ ...x, [got.read.name ?? '']: got })) }
      refresh('brought'); refresh('agent-sessions'); refresh(/^sessions:/)
      dropFound(key)
    } catch (e) { patchFound(key, { state: 'failed', line: (e as Error).message }) }
  }
  const takeSessions = async (s: Sessions) => {
    const key = `s${++n.current}`
    setFound((x) => [...x, { key, state: 'reading', found: s }])
    const h = await histNow()
    if (h && !nothingLeaves(h)) patchFound(key, { state: 'held', line: h.consent })
    else await readFound(key, s)
  }

  // Addresses that could not be added: each says why on its own row.
  const [refused, setRefused] = useState<Pending[]>([])

  /** Files, folders, zips: walked (repositories set aside when this person can add one). */
  const takeFiles = async (walkIt: (repos: boolean, named: (name: string) => void) => Promise<Walked | null>, name?: string) => {
    const repos = !!(await known())?.can_pull
    let key = name ? put({ kind: 'folder', icon: 'folder', name, doing: 'walk' }) : ''
    let w: Walked | null = null
    try {
      w = await walkIt(repos, (nm) => { if (!key) key = put({ kind: 'folder', icon: 'folder', name: nm, doing: 'walk' }) })
    } catch (e) { toast.error(e) } finally { if (key) drop(key) }
    if (!w) return
    const chats: Picked[] = []
    for (const p of w.picked) if (!p.path.includes('/') && await isChatExport(p.file)) chats.push(p)
    send(w.picked.filter((p) => !chats.includes(p)))
    for (const c of chats) void takeChat(c.file)
    for (const r of w.repos) void repo(r)
    for (const s of w.sessions ?? []) void takeSessions(s)
  }

  /** Text: addresses become sources. */
  const takeText = async (raw: string) => {
    const text = raw.trim()
    if (!text) return
    try {
      const f = await api.foundRepos({ text })
      if (!f.found) { toast.show('No repository address in that'); return }
      onOpen?.()
      if (f.links.length) addLinks(f.links, f.added)
      if (f.refused.length) setRefused((x) => [...x, ...f.refused.map((r) => ({ key: `r${++n.current}`, kind: 'repo', icon: 'branch' as GlassName, name: r.name, failed: true, line: r.said }))])
    } catch (e) { toast.error(e) }
  }

  /** A drop, read at once (its entries expire after the event): folders walked, or the
   *  address it carries. */
  const takeDrop = (dt: DataTransfer) => {
    const grabbed = entriesOf(dt)
    if (grabbed.entries.length || grabbed.loose.length) {
      const names = [...grabbed.entries.map((x) => x.name), ...grabbed.loose.map((x) => x.name)]
      void takeFiles((repos) => walkDrop(grabbed, repos, true), named(names))
    } else void takeText(dt.getData('text/uri-list') || dt.getData('text/plain'))
  }

  // The page itself takes a drop or a paste (never one aimed at a field). A drop a kit
  // Page already took (its `onFiles`) is left to it.
  const take = useRef({ drop: takeDrop, files: takeFiles, text: takeText, open: onOpen })
  take.current = { drop: takeDrop, files: takeFiles, text: takeText, open: onOpen }
  useEffect(() => {
    const field = (t: EventTarget | null) => t instanceof HTMLElement && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))
    const types = (dt: DataTransfer | null) => Array.from(dt?.types ?? [])
    const files = (dt: DataTransfer | null) => types(dt).includes('Files')
    const carries = (dt: DataTransfer | null) => types(dt).some((t) => t === 'Files' || t === 'text/uri-list' || t === 'text/plain')
    const enter = (e: DragEvent) => { if (carries(e.dataTransfer)) take.current.open?.() }
    const over = (e: DragEvent) => {
      if (e.defaultPrevented || !carries(e.dataTransfer) || (field(e.target) && !files(e.dataTransfer))) return
      e.preventDefault()
      if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy'
    }
    const onDrop = (e: DragEvent) => {
      const dt = e.dataTransfer
      if (e.defaultPrevented || !dt || !carries(dt) || (field(e.target) && !files(dt))) return
      e.preventDefault()
      take.current.drop(dt)
    }
    const paste = (e: ClipboardEvent) => {
      if (field(e.target) || !e.clipboardData) return
      const list = Array.from(e.clipboardData.files)
      const text = e.clipboardData.getData('text/plain')
      if (!list.length && !text.trim()) return
      e.preventDefault()
      if (list.length) {
        const picked = list.filter((f) => keepPath(f.name)).map((f) => ({ file: f, path: f.name }))
        void take.current.files(async () => ({ picked, repos: [] }), named(list.map((f) => f.name)))
      } else void take.current.text(text)
    }
    window.addEventListener('dragenter', enter)
    window.addEventListener('dragover', over)
    window.addEventListener('drop', onDrop)
    document.addEventListener('paste', paste)
    return () => {
      window.removeEventListener('dragenter', enter)
      window.removeEventListener('dragover', over)
      window.removeEventListener('drop', onDrop)
      document.removeEventListener('paste', paste)
    }
  }, [])

  // The pickers, for keyboards and people who do not drag. A folder is walked where the
  // browser allows it (dependency and build folders are never even counted).
  const filesIn = useRef<HTMLInputElement>(null)
  const folderIn = useRef<HTMLInputElement>(null)
  const fromPicker = (input: HTMLInputElement) => {
    const list = Array.from(input.files ?? [])
    input.value = ''
    if (!list.length) return
    const top = (f: File) => ((f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name).split('/')[0]
    void takeFiles((repos) => fromInputWalked(list, repos, true), named([...new Set(list.map(top))]))
  }
  const pickDir = () => {
    if (!canPickFolder()) { folderIn.current?.click(); return }
    void takeFiles((repos, nm) => pickFolderWalked(repos, nm, true))
  }

  // ── the one list ──
  const rows: Drop[] = []
  for (const l of links) {
    const row: Drop = {
      key: `link-${l.id}`, kind: l.kind === 'git' ? 'repo' : 'linked', icon: l.kind === 'git' ? 'branch' : 'laptop', name: l.name,
      much: l.files > 0 ? pluralize(l.files, 'file') : undefined, doing: stateWhile(l) ? (l.kind === 'git' ? 'pull' : 'send') : undefined,
      failed: l.state === 'failed', line: l.state === 'failed' ? l.failure || undefined : undefined, testid: 'drop-source',
      project: l.project_id,
    }
    if (place === 'files') {
      // in its project's folder: its standing, the computer it is on, and Unlink
      row.testid = 'folder-link'
      row.state = l.state === 'failed' ? undefined : stateLabel(l)
      row.stateTestid = 'folder-link-state'
      row.device = l.device || undefined
      if (l.left_out) row.much = [row.much, `${l.left_out} left out`].filter(Boolean).join(', ')
      if (l.can_unlink) row.verb = { label: 'Unlink', testid: 'folder-link-unlink', run: () => unlink(l.id) }
    } else {
      // one that could not be pulled can be taken back
      if (l.state === 'failed' && l.can_unlink) row.verb = { label: 'Remove', testid: 'drop-remove', run: () => unlink(l.id) }
      if (l.state === 'in_step') row.open = goTo('/files')
    }
    if (again.has(l.id) && l.state === 'in_step') row.state = ALREADY
    rows.push(row)
  }
  const sameAgain = (fs: IntakeFile[]): Partial<Drop> => {
    const a = fs.filter((f) => f.again).length
    return a === fs.length ? { state: ALREADY } : a ? { line: `${a} already here` } : {}
  }
  const byTop = new Map<string, IntakeFile[]>()
  const loose: IntakeFile[] = []
  for (const f of files) {
    if (!f.relative_path.includes('/')) { loose.push(f); continue }
    const top = f.relative_path.split('/')[0]
    byTop.set(top, [...(byTop.get(top) ?? []), f])
  }
  for (const [top, fs] of byTop) {
    const said = sameAgain(fs)
    rows.push({ key: `dir-${top}`, kind: 'folder', icon: 'folder', name: top, much: pluralize(fs.length, 'file'), ...said, line: notes[top] ?? said.line,
      open: goTo('/files?in=inbox/') })
  }
  if (loose.length > LOOSE_ROWS) {
    const kinds = new Map<FileKind, number>()
    for (const f of loose) kinds.set(f.kind, (kinds.get(f.kind) ?? 0) + 1)
    const main = [...kinds.entries()].sort((a, b) => b[1] - a[1])[0][0]
    rows.push({ key: 'loose', kind: 'file', icon: KIND_GLASS[main], name: named(loose.map((f) => f.relative_path)), much: pluralize(loose.length, 'file'),
      ...sameAgain(loose), open: goTo('/files?in=inbox/') })
  } else {
    for (const f of loose) {
      rows.push({ key: `file-${f.artifact_id}`, kind: 'file', icon: KIND_GLASS[f.kind] ?? 'file', name: f.relative_path, much: bytes(f.bytes), line: notes[f.relative_path],
        ...(f.again ? { state: ALREADY } : {}), open: goTo('/files?in=inbox/') })
    }
  }
  if (chat) {
    rows.push({
      key: 'chat', kind: 'chat', icon: 'message', name: chat.name, testid: 'drop-chat',
      much: chat.count != null ? pluralize(chat.count, 'conversation') : undefined, doing: chat.state === 'reading' ? 'read' : undefined,
      line: chat.line, failed: chat.state === 'failed',
      verb: chat.state === 'held' && chat.file ? { label: 'Read', testid: 'drop-read', run: () => { void readChat(chat.file!) } }
        : chat.state === 'failed' ? { label: 'Remove', testid: 'drop-remove', run: () => setChat(null) } : undefined,
    })
  }
  // agent sessions: each computer read is its own row
  const sessionsRow = (key: string, name: string, much: string, more: Partial<Drop> = {}): Drop => ({ key, kind: 'sessions', icon: 'bot', name, much, testid: 'drop-sessions', ...more })
  for (const [name, r] of Object.entries(foundRead)) {
    rows.push(sessionsRow(`sessions-${name}`, name, pluralize(r.read.conversations, 'session'), {
      ...sessionsSaid(r.read.conversations, r.added), open: r.key ? goTo(`/files?s=${encodeURIComponent(r.key)}`) : undefined }))
  }
  for (const f of found) {
    rows.push(sessionsRow(f.key, 'Agent sessions', pluralize(f.found.files.length, 'session'), { doing: f.state === 'reading' ? 'read' : undefined, line: f.line, failed: f.state === 'failed',
      verb: f.state === 'held' ? { label: 'Read', testid: 'drop-read-sessions', run: () => { void readFound(f.key, f.found) } }
        : f.state === 'failed' ? { label: 'Remove', testid: 'drop-remove', run: () => dropFound(f.key) } : undefined }))
  }
  for (const p of [...refused, ...pending]) {
    rows.push({ ...p, verb: p.failed ? { label: 'Remove', testid: 'drop-remove', run: () => { drop(p.key); setRefused((x) => x.filter((y) => y.key !== p.key)) } } : undefined })
  }

  // Home: this computer's agent sessions, one press (what it did on its row).
  const bringRow: Drop | null = place === 'home' && pc ? {
    key: 'bring-here', kind: 'sessions', icon: 'bot', testid: 'drop-bring-here',
    name: pc.how === 'browser' ? 'Agent sessions from this computer' : `Agent sessions on ${pc.name}`,
    doing: bring.busy ? 'read' : undefined, failed: !!bring.failed,
    line: bring.failed || (bring.done ? (bring.said === ALREADY ? undefined : bring.said) : pc.how === 'browser' ? WHICH_FOLDER : undefined),
    state: bring.done && bring.said === ALREADY ? ALREADY : undefined,
    verb: bring.busy ? undefined : { label: pc.how === 'browser' ? 'Choose folder' : 'Bring in', testid: 'drop-bring', run: bring.run },
  } : null

  const chooseFiles: Verb = { label: 'Choose', testid: 'dz-browse', run: () => filesIn.current?.click() }
  const chooseFolder: Verb = { label: 'Choose', testid: 'dz-browse-folder', run: pickDir }
  const ways: ReactNode = open ? (
    <>
      <input ref={filesIn} type="file" multiple hidden data-testid="drop-input" onChange={(e) => fromPicker(e.target)} />
      <input ref={folderIn} type="file" multiple hidden data-testid="drop-input-folder"
        {...({ webkitdirectory: '', directory: '' } as Record<string, string>)} onChange={(e) => fromPicker(e.target)} />
      {bring.input}
      <Row mark="file" title="Drop or paste files, folders or links" verb={chooseFiles} onOpen={chooseFiles.run} testid="drop-zone" />
      <Row mark="folder" title="A folder" verb={chooseFolder} onOpen={chooseFolder.run} />
      {bringRow && <DropRow r={bringRow} />}
      {place === 'files' && <AnotherComputer />}
    </>
  ) : null
  // Files lists what landed in the inbox itself: a drop's row stays only while it is on its
  // way, or when it has something to say ("Already here", what was left out). Its sources
  // are in the folder of the project each feeds (`sources`).
  const source = (r: Drop) => r.key.startsWith('link-')
  const shown = place === 'files' ? rows.filter((r) => !source(r) && (!/^(dir|file)-|^loose$/.test(r.key) || r.state || r.line)) : rows
  /** Files: the rows of the sources whose project `where` takes. */
  const sources = (where: (project: string | null) => boolean): ReactNode[] =>
    place === 'files' ? rows.filter((r) => source(r) && where(r.project ?? null)).map((r) => <DropRow key={r.key} r={r} />) : []
  /** For a kit Page's `onFiles`: the drop itself when there is one (folders walked), else the files. */
  const takeFilesNow = (got: File[], dt?: DataTransfer) => {
    if (dt) { takeDrop(dt); return }
    const picked = got.filter((f) => keepPath(f.name)).map((f) => ({ file: f, path: f.name }))
    void takeFiles(async () => ({ picked, repos: [] }), named(got.map((f) => f.name)))
  }
  return { ways, rows: shown.map((r) => <DropRow key={r.key} r={r} />), sources, take: takeFilesNow }
}

// Dropped files → [{file, path}] with each file's RELATIVE path (the folder
// structure a browser exposes for a dropped folder; a web page never sees the
// absolute path on disk). What a folder leaves out (hidden files, dependency and
// build folders, its own .gitignore files) is the same everywhere (lib/ignore.ts).
// Mirrors the server's kind map (backend/intake_ai/profile.py).
// A walk asked to look for repositories (`repos`) stops at a folder holding `.git` with a
// remote: only its `.git/config` is read (its remotes, sign-ins scrubbed: sense.ts), and its
// files are walked later only if it cannot be pulled.
// A walk asked to look for agent sessions (`sessions`) sets aside a dropped folder that holds
// them (sessions.ts): none of its files comes in as a file.
import type { FileKind } from '../../api/types'
import { GITIGNORE, GitIgnore, VENV_MARK, hidden, byName, keepPaths, leaveOut } from '../../lib/ignore'
import { remoteLines } from './sense'
import { sessionsIn, treeOf, type Node, type Sessions } from './sessions'

export type Picked = { file: File; path: string }
/** A folder that is a git repository with a remote: `config` is its remotes alone;
 *  `files` walks it as plain files (when it cannot be pulled). */
export type Repo = { path: string; name: string; config: string; files: () => Promise<Picked[]> }
export type Walked = { picked: Picked[]; repos: Repo[]; sessions?: Sessions[] }

const EXT_KIND: Record<string, FileKind> = {}
for (const [kind, exts] of Object.entries({
  video: 'mp4 mov m4v mkv webm avi wmv mts m2ts mxf 3gp mpg mpeg',
  audio: 'mp3 wav aac m4a flac ogg oga opus aif aiff wma',
  image: 'jpg jpeg png gif webp heic heif tif tiff bmp svg raw cr2 cr3 nef arw dng psd',
  doc: 'pdf doc docx odt rtf pages md markdown txt tex epub',
  data: 'csv tsv xls xlsx ods numbers json jsonl parquet sqlite db xml yaml yml toml ini cfg',
  slides: 'ppt pptx key odp',
  code: 'py js mjs cjs ts tsx jsx go rs java rb php c cc cpp h hpp cs swift kt kts sh bash zsh ps1 sql html css scss sass less ' +
    'vue svelte sol scala lua dart zig ex exs erl hs ml r jl tf proto graphql gradle ipynb',
  edit: 'prproj aep fcpxml fcpbundle drp veg kdenlive mlt otio aaf edl',
  archive: 'zip tar gz tgz 7z rar',
} as Record<FileKind, string>)) for (const e of exts.split(' ')) EXT_KIND[e] = kind as FileKind

export const extOf = (name: string) => { const m = /\.([A-Za-z0-9]{1,12})$/.exec(name); return m ? m[1].toLowerCase() : '' }
export const kindOf = (name: string): FileKind => EXT_KIND[extOf(name)] ?? 'other'

/** A path that never comes in, by the path alone. */
export const keepPath = (path: string) => { const parts = path.split('/').filter(Boolean); return !hidden(parts) && !parts.some(byName) }

/** Files a walk looks at before the most relevant are chosen (a drop's own limits come later). */
const LOOK_CAP = 50000

const readEntries = (r: FileSystemDirectoryReader) => new Promise<FileSystemEntry[]>((res, rej) => r.readEntries(res, rej))
const entryFile = (e: FileSystemFileEntry) => new Promise<File>((res, rej) => e.file(res, rej))

async function allEntries(dir: FileSystemDirectoryEntry): Promise<FileSystemEntry[]> {
  const reader = dir.createReader()
  const out: FileSystemEntry[] = []
  for (;;) { // readEntries hands back batches (≤100) until an empty one
    const batch = await readEntries(reader)
    if (!batch.length) return out
    out.push(...batch)
  }
}

const subFile = (dir: FileSystemDirectoryEntry, name: string) =>
  new Promise<File | null>((res) => dir.getFile(name, {}, (f) => (f as FileSystemFileEntry).file(res, () => res(null)), () => res(null)))

/** The remotes of a `.git` folder's config ('' when it names none or cannot be read). */
async function configOf(read: () => Promise<File | null>): Promise<string> {
  try { const f = await read(); return f ? remoteLines(await f.text()) : '' } catch { return '' }
}

async function walk(entry: FileSystemEntry, rel: string, siblings: string[], out: Picked[], git: GitIgnore, repos?: Repo[]): Promise<void> {
  if (out.length >= LOOK_CAP || leaveOut(rel, entry.isDirectory, siblings, git)) return
  if (entry.isFile) {
    out.push({ file: await entryFile(entry as FileSystemFileEntry), path: rel })
  } else if (entry.isDirectory) {
    const kids = await allEntries(entry as FileSystemDirectoryEntry)
    const names = kids.map((k) => k.name)
    if (names.includes(VENV_MARK)) return // a virtual environment, whatever its name
    const dotgit = repos && kids.find((k) => k.isDirectory && k.name === '.git')
    const config = dotgit ? await configOf(() => subFile(dotgit as FileSystemDirectoryEntry, 'config')) : ''
    if (repos && config) {
      repos.push({ path: rel, name: entry.name, config, files: async () => { const o: Picked[] = []; await walk(entry, rel, siblings, o, new GitIgnore()); return o } })
      return
    }
    const ignoreFile = kids.find((k) => k.isFile && k.name === GITIGNORE)
    if (ignoreFile) {
      try { git.add(rel, await (await entryFile(ignoreFile as FileSystemFileEntry)).text()) } catch { /* unreadable: nothing to add */ }
    }
    for (const k of kids) await walk(k, `${rel}/${k.name}`, names, out, git, repos)
  }
}

/** Grab the drop's entries NOW (they expire after the event), walk them later. */
export function entriesOf(dt: DataTransfer): { entries: FileSystemEntry[]; loose: File[] } {
  const entries: FileSystemEntry[] = []
  const loose: File[] = []
  for (const item of Array.from(dt.items)) {
    if (item.kind !== 'file') continue
    const e = item.webkitGetAsEntry?.()
    if (e) entries.push(e)
    else { const f = item.getAsFile(); if (f) loose.push(f) }
  }
  if (!entries.length && !loose.length) loose.push(...Array.from(dt.files))
  return { entries, loose }
}

const entryNode = (e: FileSystemEntry): Node => e.isDirectory
  ? { name: e.name, dir: true, kids: async () => (await allEntries(e as FileSystemDirectoryEntry)).map(entryNode) }
  : { name: e.name, dir: false, file: () => entryFile(e as FileSystemFileEntry) }

/** A drop walked; with `repos`, folders that are repositories with a remote are set aside;
 *  with `sessions`, folders that hold agent sessions. */
export async function walkDrop({ entries, loose }: { entries: FileSystemEntry[]; loose: File[] }, repos: boolean, sessions = false): Promise<Walked> {
  const out: Picked[] = loose.filter((f) => keepPath(f.name)).map((f) => ({ file: f, path: f.name }))
  const found: Repo[] = []
  const held: Sessions[] = []
  const names = entries.map((e) => e.name)
  for (const e of entries) {
    const s = sessions && e.isDirectory ? await sessionsIn(entryNode(e)) : null
    if (s) held.push(s)
    else await walk(e, e.name, names, out, new GitIgnore(), repos ? found : undefined)
  }
  return { picked: out, repos: found, sessions: held }
}

type DirHandle = FileSystemDirectoryHandle & { values(): AsyncIterable<FileSystemHandle> }
type PickerWindow = Window & { showDirectoryPicker?: () => Promise<FileSystemDirectoryHandle> }

const handleNode = (h: FileSystemHandle): Node => h.kind === 'directory'
  ? { name: h.name, dir: true, kids: async () => { const o: Node[] = []; for await (const k of (h as DirHandle).values()) o.push(handleNode(k)); return o } }
  : { name: h.name, dir: false, file: () => (h as FileSystemFileHandle).getFile() }

async function walkHandle(h: FileSystemHandle, rel: string, siblings: string[], out: Picked[], git: GitIgnore, repos?: Repo[]): Promise<void> {
  const isDir = h.kind === 'directory'
  if (out.length >= LOOK_CAP || leaveOut(rel, isDir, siblings, git)) return
  if (!isDir) { out.push({ file: await (h as FileSystemFileHandle).getFile(), path: rel }); return }
  const kids: FileSystemHandle[] = []
  for await (const k of (h as DirHandle).values()) kids.push(k)
  const names = kids.map((k) => k.name)
  if (names.includes(VENV_MARK)) return // a virtual environment, whatever its name
  const dotgit = repos && kids.find((k) => k.kind === 'directory' && k.name === '.git')
  const config = dotgit ? await configOf(async () => (await (dotgit as FileSystemDirectoryHandle).getFileHandle('config')).getFile()) : ''
  if (repos && config) {
    repos.push({ path: rel, name: h.name, config, files: async () => { const o: Picked[] = []; await walkHandle(h, rel, siblings, o, new GitIgnore()); return o } })
    return
  }
  const ignoreFile = kids.find((k) => k.kind === 'file' && k.name === GITIGNORE)
  if (ignoreFile) {
    try { git.add(rel, await (await (ignoreFile as FileSystemFileHandle).getFile()).text()) } catch { /* unreadable: nothing to add */ }
  }
  for (const k of kids) await walkHandle(k, `${rel}/${k.name}`, names, out, git, repos)
}

/** Whether this browser can hand over a folder to walk (so dependency and build
 *  folders are never even counted). Where it cannot, the plain folder input is used. */
export const canPickFolder = () => typeof (window as PickerWindow).showDirectoryPicker === 'function'

/** Ask for a folder and walk it, leaving out what a drop leaves out, with repositories set
 *  aside when `repos` (agent sessions when `sessions`); `named` hears the folder's name once
 *  it is picked, before the walk. null = cancelled. */
export async function pickFolderWalked(repos: boolean, named?: (name: string) => void, sessions = false): Promise<Walked | null> {
  let dir: FileSystemDirectoryHandle
  try { dir = await (window as PickerWindow).showDirectoryPicker!() } catch { return null }
  named?.(dir.name)
  const held = sessions ? await sessionsIn(handleNode(dir)) : null
  if (held) return { picked: [], repos: [], sessions: [held] }
  const out: Picked[] = []
  const found: Repo[] = []
  await walkHandle(dir, dir.name, [dir.name], out, new GitIgnore(), repos ? found : undefined)
  return { picked: out, repos: found }
}

/** Agent sessions only, from a folder the person picks (the browser's own folder picker;
 *  nothing else in it is read): null when cancelled, `found: null` when the folder holds
 *  none. Where the browser has no folder picker, the caller's folder input is used. */
export async function pickSessions(): Promise<{ found: Sessions | null } | null> {
  let dir: FileSystemDirectoryHandle
  try { dir = await (window as PickerWindow).showDirectoryPicker!() } catch { return null }
  return { found: await sessionsIn(handleNode(dir)) }
}

/** The same from a folder input's list (webkitdirectory): the sessions of its top folder. */
export async function sessionsOfInput(list: FileList | File[] | null): Promise<Sessions | null> {
  const all = Array.from(list ?? []).map((f) => ({ file: f, path: (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name }))
  for (const top of treeOf(all)) {
    const s = await sessionsIn(top)
    if (s) return s
  }
  return null
}

/** <input type=file> (with or without webkitdirectory) → picked files, with the folder's
 *  .gitignore files read and followed; repositories (a `.git/config` naming a remote) set
 *  aside when `repos`, and folders holding agent sessions when `sessions`. */
export async function fromInputWalked(list: FileList | File[] | null, repos: boolean, sessions = false): Promise<Walked> {
  let all = Array.from(list ?? []).map((f) => ({ file: f, path: (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name }))
  const held: Sessions[] = []
  for (const top of sessions ? treeOf(all) : []) {
    const s = await sessionsIn(top)
    if (!s) continue
    held.push(s)
    all = all.filter((p) => p.path.split('/')[0] !== top.name)
  }
  const ignores: Record<string, string> = {}
  for (const p of all) {
    if (p.path.split('/').pop() !== GITIGNORE) continue
    try { ignores[p.path] = await p.file.text() } catch { /* unreadable: nothing to add */ }
  }
  const kept = keepPaths(all.map((p) => p.path), ignores)
  const picked = all.filter((p) => kept.has(p.path))
  if (!repos) return { picked, repos: [], sessions: held }
  const found: Repo[] = []
  for (const p of all) {
    const m = /^(.*?)\/\.git\/config$/.exec(p.path)
    if (!m || m[1].includes('/.git')) continue
    const config = await configOf(async () => p.file)
    if (!config) continue
    const under = (x: Picked) => x.path.startsWith(`${m[1]}/`)
    const mine = picked.filter(under)
    found.push({ path: m[1], name: m[1].split('/').pop() ?? m[1], config, files: async () => mine })
  }
  const inRepo = (x: Picked) => found.some((r) => x.path.startsWith(`${r.path}/`))
  return { picked: picked.filter((x) => !inRepo(x)), repos: found, sessions: held }
}

/** One plain line for what a drop left out, or '' when nothing was. */
export function leftOutLine(r: { skipped: string[]; left_out?: number }): string {
  const over = r.left_out ?? 0
  if (over) return `${over} ${over === 1 ? 'file' : 'files'} left out: over what one drop takes`
  const n = r.skipped.length
  return n ? `${n} hidden or dependency ${n === 1 ? 'file' : 'files'} left out` : ''
}

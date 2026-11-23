// Agent sessions in a dropped folder, from any computer: found by the layout the host's own
// reader looks in (backend/intake_ai/history.py `session_files`: `*.jsonl` inside a
// `projects` or `sessions` folder of a dot-folder of the home folder, up to four folders
// down) and by shape (the files open like transcripts: sense.ts). A dropped folder counts as:
// * a home folder holding such a dot-folder (not a project: no `.git`, no project file);
// * one such dot-folder (on Windows an ordinary visible folder, still named `.something`);
// * its `projects` or `sessions` folder, or one project's folder in it (not a project, and
//   for the last, mostly transcripts).
// Only the session files are sent, each its opening part; nothing else in the folder comes in.
import { isManifest } from '../../lib/ignore'
import { isTranscript, SESSION_HEAD } from './sense'

/** A folder or a file in a drop, however the browser handed it over. */
export type Node = { name: string; dir: boolean; kids?: () => Promise<Node[]>; file?: () => Promise<File> }
/** Session files found in one dropped folder. */
export type Sessions = { name: string; files: File[] }

const SESSION_DIRS = ['projects', 'sessions']
const SESSION_DEPTH = 4
/** Session files read at once (= history.MAX_FILES), and the most sent in one go (the host takes 64 MB). */
export const SESSION_FILES = 2000
const SESSION_BODY = 60 * 1024 * 1024
/** Session files looked at to find the newest, and entries listed to find them. */
const LOOK_FILES = 5000
const LOOK_ENTRIES = 50000
const SNIFF = 5

const kidsOf = async (n: Node): Promise<Node[]> => { try { return n.dir && n.kids ? await n.kids() : [] } catch { return [] } }
const isBase = (n: Node) => n.dir && SESSION_DIRS.includes(n.name)
const isJsonl = (n: Node) => !n.dir && /\.jsonl$/i.test(n.name)
const project = (kids: Node[]) => kids.some((k) => (k.dir && k.name === '.git') || (!k.dir && isManifest(k.name)))

/** `*.jsonl` files up to four folders below `base` (as the host's reader walks), newest first. */
async function jsonlUnder(base: Node, out: Node[], seen: { n: number }): Promise<void> {
  const stack: [Node, number][] = [[base, 0]]
  while (stack.length && out.length < LOOK_FILES && seen.n < LOOK_ENTRIES) {
    const [folder, depth] = stack.pop()!
    for (const k of await kidsOf(folder)) {
      seen.n++
      if (k.dir && depth < SESSION_DEPTH) stack.push([k, depth + 1])
      else if (isJsonl(k)) out.push(k)
    }
  }
}

async function files(nodes: Node[]): Promise<File[]> {
  const out: File[] = []
  for (const n of nodes) { try { if (n.file) out.push(await n.file()) } catch { /* unreadable: left out */ } }
  return out.sort((a, b) => b.lastModified - a.lastModified)
}

/** The session files this dropped folder holds, when it is one of the layouts above and its
 *  newest files open like transcripts; null when it is not (it comes in as files). */
export async function sessionsIn(top: Node): Promise<Sessions | null> {
  if (!top.dir) return null
  const kids = await kidsOf(top)
  const bases: Node[] = []
  if (top.name.startsWith('.')) bases.push(...kids.filter(isBase))
  else if (!project(kids)) {
    for (const k of kids) if (k.dir && k.name.startsWith('.')) bases.push(...(await kidsOf(k)).filter(isBase))
    if (!bases.length && SESSION_DIRS.includes(top.name)) {
      // its projects or sessions folder: not a folder of projects (none of its folders is one)
      let mine = true
      for (const k of kids) if (k.dir && project(await kidsOf(k))) { mine = false; break }
      if (mine) bases.push(top)
    }
    if (!bases.length) {
      // one project's sessions: its own files mostly transcripts
      const own = kids.filter((k) => !k.dir)
      if (own.length && own.filter(isJsonl).length * 2 > own.length) bases.push(top)
    }
  }
  const found: Node[] = []
  const seen = { n: 0 }
  for (const b of bases) await jsonlUnder(b, found, seen)
  if (!found.length) return null
  const all = await files(found)
  const sniffed = await Promise.all(all.slice(0, SNIFF).map(isTranscript))
  return sniffed.some(Boolean) ? { name: top.name, files: all.slice(0, SESSION_FILES) } : null
}

/** What is sent: each session file's opening part (newest first), as many as fit. */
export async function sessionTexts(list: File[]): Promise<string[]> {
  const out: string[] = []
  const enc = new TextEncoder()
  let total = 0
  for (const f of list) {
    if (out.length >= SESSION_FILES) break
    if (!f.size) continue
    let text: string
    try { text = await f.slice(0, SESSION_HEAD).text() } catch { continue }
    const size = enc.encode(JSON.stringify(text)).length + 1
    if (total + size > SESSION_BODY) continue
    out.push(text)
    total += size
  }
  return out
}

/** A flat list of files with their relative paths (a folder picked with the file input) as
 *  a tree of its top folders. */
export function treeOf(list: { file: File; path: string }[]): Node[] {
  type Dir = { name: string; dirs: Map<string, Dir>; files: Node[] }
  const root: Dir = { name: '', dirs: new Map(), files: [] }
  for (const p of list) {
    const parts = p.path.split('/').filter(Boolean)
    let d = root
    for (const seg of parts.slice(0, -1)) {
      let next = d.dirs.get(seg)
      if (!next) { next = { name: seg, dirs: new Map(), files: [] }; d.dirs.set(seg, next) }
      d = next
    }
    const name = parts[parts.length - 1]
    if (name) d.files.push({ name, dir: false, file: async () => p.file })
  }
  const node = (d: Dir): Node => ({ name: d.name, dir: true, kids: async () => [...[...d.dirs.values()].map(node), ...d.files] })
  return [...root.dirs.values()].map(node)
}

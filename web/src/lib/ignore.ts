// What a dropped folder leaves out, and what comes first when it is too big: the same
// rules as the host's backend/intake_ai/ignore.py and the linked folder's client.
// Hidden files (but CI config), dependency and cache folders, build output beside a
// project file, and what the folder's own .gitignore files say (root and nested).
// Past a drop's limits, the most relevant come in: text first, newest first.
// Pure: no browser objects, so it runs anywhere.

const ALWAYS = new Set('node_modules bower_components jspm_packages __pycache__ site-packages venv thumbs.db desktop.ini'.split(' '))
const ALWAYS_SUFFIXES = ['.egg-info', '.pyc', '.pyo']
const BUILD = new Set('dist build out target coverage htmlcov vendor pods'.split(' '))
const MANIFESTS = new Set(('package.json pyproject.toml setup.py setup.cfg cargo.toml go.mod pom.xml build.gradle ' +
  'build.gradle.kts settings.gradle composer.json gemfile mix.exs podfile package.swift cmakelists.txt makefile ' +
  'foundry.toml hardhat.config.js hardhat.config.ts deno.json pubspec.yaml build.sbt').split(' '))
const MANIFEST_SUFFIXES = ['.csproj', '.fsproj', '.sln']
const CI_FILES = new Set(['.gitlab-ci.yml', '.travis.yml'])
const CI_DIRS = new Set(['.circleci'])
export const VENV_MARK = 'pyvenv.cfg'
export const GITIGNORE = '.gitignore'
const BINARY_EXTS = new Set(('mp4 mov m4v mkv webm avi wmv mts m2ts mxf 3gp mpg mpeg mp3 wav aac m4a flac ogg oga opus aif ' +
  'aiff wma jpg jpeg png gif webp heic heif tif tiff bmp ico icns raw cr2 cr3 nef arw dng psd ' +
  'pdf doc docx odt pages epub xls xlsx ods numbers ppt pptx key odp parquet sqlite sqlite3 db ' +
  'zip tar gz tgz bz2 xz 7z rar jar war whl egg dmg iso exe dll so dylib a o obj lib bin class ' +
  'pyc pyo wasm woff woff2 ttf otf eot prproj aep fcpbundle drp veg').split(' '))

const extOf = (name: string) => { const m = /\.([A-Za-z0-9]{1,12})$/.exec(name); return m ? m[1].toLowerCase() : '' }
export const likelyText = (path: string) => !BINARY_EXTS.has(extOf(path.split('/').pop() ?? ''))

function hiddenOk(parts: string[], i: number): boolean {
  const seg = parts[i]
  if (CI_DIRS.has(seg)) return true
  if (CI_FILES.has(seg)) return i === parts.length - 1
  if (seg === '.github') return i === parts.length - 1 || parts[i + 1] === 'workflows'
  return false
}
export const hidden = (parts: string[]) => parts.some((p, i) => p.startsWith('.') && !hiddenOk(parts, i))
export const byName = (name: string) => { const low = name.toLowerCase(); return ALWAYS.has(low) || ALWAYS_SUFFIXES.some((s) => low.endsWith(s)) }
export const isManifest = (name: string) => { const low = name.toLowerCase(); return MANIFESTS.has(low) || MANIFEST_SUFFIXES.some((s) => low.endsWith(s)) }
const hasManifest = (names: Iterable<string>) => { for (const n of names) if (isManifest(n)) return true; return false }

const esc = (c: string) => c.replace(/[.*+?^${}()|[\]\\/-]/g, '\\$&')

function glob(pat: string): string {
  let out = ''
  let i = 0
  const n = pat.length
  while (i < n) {
    const c = pat[i]
    if (c === '*') {
      if (pat.startsWith('**', i)) {
        const j = i + 2
        if (j < n && pat[j] === '/') { out += '(?:.*/)?'; i = j + 1; continue }
        out += '.*'; i = j; continue
      }
      out += '[^/]*'
    } else if (c === '?') out += '[^/]'
    else if (c === '[') {
      let j = i + 1
      if (j < n && (pat[j] === '!' || pat[j] === '^')) j++
      if (j < n && pat[j] === ']') j++
      while (j < n && pat[j] !== ']') j++
      if (j >= n) out += '\\['
      else {
        let body = pat.slice(i + 1, j)
        if (body[0] === '!' || body[0] === '^') body = '^' + body.slice(1)
        out += '[' + body.replace(/\\/g, '\\\\') + ']'
        i = j
      }
    } else if (c === '\\' && i + 1 < n) { out += esc(pat[i + 1]); i += 2; continue }
    else out += esc(c)
    i++
  }
  return out
}

type Rule = { base: string; rx: RegExp; neg: boolean; dirOnly: boolean }

/** The .gitignore lines met so far in one walk, each with the folder it was found in. */
export class GitIgnore {
  rules: Rule[] = []

  add(base: string, text: string): void {
    base = base.replace(/^\/+|\/+$/g, '')
    for (const raw of text.split(/\r?\n/)) {
      if (!raw.trim() || raw.startsWith('#')) continue
      let line = raw.replace(/(?<!\\)\s+$/, '')
      const neg = line.startsWith('!')
      if (neg) line = line.slice(1)
      else if (line.startsWith('\\')) line = line.slice(1)
      const dirOnly = line.endsWith('/')
      line = line.replace(/\/+$/, '')
      if (!line) continue
      const anchored = line.includes('/')
      line = line.replace(/^\/+/, '')
      try {
        this.rules.push({ base, rx: new RegExp((anchored ? '^' : '^(?:.*/)?') + glob(line) + '$'), neg, dirOnly })
      } catch { /* a line git would not read either */ }
    }
  }

  ignored(rel: string, isDir: boolean): boolean {
    let hit = false
    for (const r of this.rules) {
      let sub = rel
      if (r.base) {
        if (!rel.startsWith(r.base + '/')) continue
        sub = rel.slice(r.base.length + 1)
      }
      if (r.dirOnly && !isDir) continue
      if (r.rx.test(sub)) hit = !r.neg
    }
    return hit
  }
}

/** One entry of a walk: left out? `siblings`: the names next to it. */
export function leaveOut(rel: string, isDir: boolean, siblings: Iterable<string>, git?: GitIgnore): boolean {
  const parts = rel.split('/').filter(Boolean)
  if (!parts.length || hidden(parts) || byName(parts[parts.length - 1])) return true
  if (isDir && BUILD.has(parts[parts.length - 1].toLowerCase()) && hasManifest(siblings)) return true
  return !!git && git.ignored(parts.join('/'), isDir)
}

/** A flat list of paths (a folder picked with the file input): what comes in. `gitignores`:
 *  the text of each .gitignore in the list, by its path. Every folder of a path is checked
 *  first, as a walk would. */
export function keepPaths(paths: string[], gitignores: Record<string, string>): Set<string> {
  const git = new GitIgnore()
  for (const p of Object.keys(gitignores).sort((a, b) => a.split('/').length - b.split('/').length || a.localeCompare(b))) {
    git.add(p.split('/').slice(0, -1).join('/'), gitignores[p])
  }
  const names = new Map<string, Set<string>>()
  for (const p of paths) {
    const parts = p.split('/')
    for (let i = 0; i < parts.length; i++) {
      const dir = parts.slice(0, i).join('/')
      const set = names.get(dir) ?? new Set<string>()
      set.add(parts[i]); names.set(dir, set)
    }
  }
  const dirOut = new Map<string, boolean>()
  const dirLeft = (dir: string): boolean => {
    const known = dirOut.get(dir)
    if (known !== undefined) return known
    const parts = dir.split('/')
    const parent = parts.slice(0, -1).join('/')
    const out = (parent !== '' && dirLeft(parent)) || leaveOut(dir, true, names.get(parent) ?? [], git)
      || (names.get(dir)?.has(VENV_MARK) ?? false)
    dirOut.set(dir, out)
    return out
  }
  const kept = new Set<string>()
  for (const p of paths) {
    const parts = p.split('/')
    const parent = parts.slice(0, -1).join('/')
    if (parent && dirLeft(parent)) continue
    if (!leaveOut(p, false, names.get(parent) ?? [], git)) kept.add(p)
  }
  return kept
}

export type Limits = { files: number; file_bytes: number; total_bytes: number }

/** A zip dropped on its own: the host unpacks it (backend/intake_ai/unzip.py) and holds the
 *  files inside it to the drop's limits, so only the whole drop's size bounds the zip here. */
export const unpacks = (path: string) => !path.includes('/') && extOf(path) === 'zip'

/** The most relevant up to a drop's limits (text first, newest first), and how many were left out. */
export function chooseDrop<T>(items: T[], limits: Limits, info: (x: T) => { path: string; bytes: number; modified: number }): { keep: T[]; left: number } {
  const ranked = items.map((x) => ({ x, i: info(x) })).sort((a, b) =>
    Number(!likelyText(a.i.path)) - Number(!likelyText(b.i.path)) || b.i.modified - a.i.modified || (a.i.path < b.i.path ? -1 : a.i.path > b.i.path ? 1 : 0))
  const keep: T[] = []
  let total = 0
  for (const { x, i } of ranked) {
    if (keep.length >= limits.files) break
    if (i.bytes > (unpacks(i.path) ? limits.total_bytes : limits.file_bytes) || total + i.bytes > limits.total_bytes) continue
    keep.push(x); total += i.bytes
  }
  return { keep, left: items.length - keep.length }
}

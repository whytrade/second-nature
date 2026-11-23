// Smart drop, the browser half: only what must happen before anything leaves this
// computer. What an address is, and which remote a repository names, is decided by the
// host (backend/git_sources.py: addresses_in, remote_of; tested there). Here:
// a repository folder's config is cut down to its remotes with any sign-in scrubbed
// (nothing else in it is ever sent), a dropped file is looked at to see whether it
// is a chat export (the host reads it to be sure; one it cannot read comes in as a file),
// and a session file to see whether it opens like an agent transcript (sessions.ts).

/** A git config cut down to its `[remote …]` sections' `url` lines, sign-ins removed;
 *  '' when it names no remote. */
export function remoteLines(config: string): string {
  const out: string[] = []
  let inRemote = false
  for (const raw of config.slice(0, 20000).split(/\r?\n/)) {
    const sec = /^\s*\[\s*([A-Za-z0-9.-]+)(\s+"[^"]*")?\s*\]/.exec(raw)
    if (sec) {
      inRemote = /^remote(\.|$)/i.test(sec[1])
      if (inRemote) out.push(sec[0].trim())
      continue
    }
    if (inRemote && /^\s*url\s*=/i.test(raw)) out.push(`\turl = ${scrub(raw.replace(/^\s*url\s*=\s*/i, ''))}`)
  }
  return out.some((l) => l.startsWith('\turl')) ? out.join('\n') + '\n' : ''
}

/** An address without its sign-in: `scheme://user:secret@` loses the user part (an ssh
 *  user name alone stays: it is not a secret). */
export function scrub(url: string): string {
  return url.replace(/([A-Za-z][A-Za-z0-9+.-]*):\/\/([^/\s@"]*)@/g, (all, scheme: string, user: string) =>
    (scheme.toLowerCase() === 'ssh' && !user.includes(':') ? all : `${scheme}://`))
}

const ext = (name: string) => (/\.([A-Za-z0-9]{1,12})$/.exec(name)?.[1] ?? '').toLowerCase()

/** The names inside a zip, from its central directory (read from the end of the file;
 *  nothing is unpacked). [] when it cannot be read this way. */
export async function zipNames(f: File): Promise<string[]> {
  const tailLen = Math.min(f.size, 65557)
  const tail = new DataView(await f.slice(f.size - tailLen).arrayBuffer())
  let eocd = -1
  for (let i = tailLen - 22; i >= 0; i--) if (tail.getUint32(i, true) === 0x06054b50) { eocd = i; break }
  if (eocd < 0) return []
  const size = tail.getUint32(eocd + 12, true)
  const at = tail.getUint32(eocd + 16, true)
  if (at === 0xffffffff || size > 16 * 1024 * 1024 || at + size > f.size) return []
  const cd = new DataView(await f.slice(at, at + size).arrayBuffer())
  const names: string[] = []
  const text = new TextDecoder()
  for (let p = 0; p + 46 <= cd.byteLength && cd.getUint32(p, true) === 0x02014b50;) {
    const n = cd.getUint16(p + 28, true), x = cd.getUint16(p + 30, true), c = cd.getUint16(p + 32, true)
    names.push(text.decode(new Uint8Array(cd.buffer, cd.byteOffset + p + 46, Math.min(n, cd.byteLength - p - 46))))
    p += 46 + n + x + c
  }
  return names
}

/** A conversations file (a list of conversations in one of the shapes the host reads),
 *  or the zip it came in. */
export async function isChatExport(f: File): Promise<boolean> {
  try {
    if (ext(f.name) === 'json') {
      const head = await f.slice(0, 65536).text()
      return /^\s*[[{]/.test(head.replace(/^\uFEFF/, '')) && /"(mapping|chat_messages)"\s*:/.test(head)
    }
    if (ext(f.name) === 'zip') return (await zipNames(f)).some((n) => n.split('/').pop() === 'conversations.json')
  } catch { /* unreadable here: it comes in as a file */ }
  return false
}

/** How much of a session file is read, here and at the host (backend/intake_ai/history.py:
 *  HEAD_BYTES): the opening request is near the top. */
export const SESSION_HEAD = 256 * 1024

const asObject = (v: unknown): Record<string, unknown> | null => (v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, unknown> : null)

/** One line of a transcript in a shape the host reads (history.py `_event`): a turn with a
 *  role, or a user/assistant type, and content. */
export function transcriptLine(line: string): boolean {
  let o: Record<string, unknown> | null
  try { o = asObject(JSON.parse(line)) } catch { return false }
  if (!o) return false
  const inner = asObject(o.message) ?? asObject(o.payload) ?? o
  const role = o.role ?? inner.role ?? (o.type === 'user' || o.type === 'assistant' ? o.type : '')
  return (role === 'user' || role === 'assistant') && inner.content !== undefined
}

/** A session file that opens like an agent transcript: one of its first lines is a turn in
 *  a shape the host reads (the host reads it to be sure). */
export async function isTranscript(f: File): Promise<boolean> {
  try {
    const lines = (await f.slice(0, SESSION_HEAD).text()).split('\n')
    if (f.size > SESSION_HEAD) lines.pop() // cut off mid-line
    return lines.slice(0, 200).some(transcriptLine)
  } catch { return false }
}

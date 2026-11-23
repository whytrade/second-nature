type Line = { kind: 'add' | 'del' | 'ctx' | 'hunk'; text: string }
type FileDiff = { path: string; lines: Line[] }

/** A unified diff into files and their lines (headers dropped: the path says it). */
export function parseDiff(text: string): FileDiff[] {
  const files: FileDiff[] = []
  let cur: FileDiff | null = null
  for (const raw of text.replace(/\r/g, '').split('\n')) {
    if (raw.startsWith('diff --git') || raw.startsWith('index ') || raw.startsWith('--- ')) continue
    if (raw.startsWith('+++ ')) {
      cur = { path: raw.slice(4).replace(/^b\//, ''), lines: [] }
      files.push(cur)
      continue
    }
    if (!cur) continue
    if (raw.startsWith('@@')) { if (cur.lines.length) cur.lines.push({ kind: 'hunk', text: raw.replace(/^@@[^@]*@@\s?/, '') || '…' }) }
    else if (raw.startsWith('+')) cur.lines.push({ kind: 'add', text: raw.slice(1) })
    else if (raw.startsWith('-')) cur.lines.push({ kind: 'del', text: raw.slice(1) })
    else if (raw.startsWith(' ')) cur.lines.push({ kind: 'ctx', text: raw.slice(1) })
  }
  return files
}

/** Changed files, each as its lines: what goes, what comes, a little around them. */
export function Diff({ text }: { text: string }) {
  return (
    <div className="k-diff" data-testid="result-diff">
      {parseDiff(text).map((f) => (
        <section key={f.path}>
          <h4>{f.path}</h4>
          <pre>{f.lines.map((l, i) => <span key={i} data-l={l.kind}>{l.text || ' '}{'\n'}</span>)}</pre>
        </section>
      ))}
    </div>
  )
}

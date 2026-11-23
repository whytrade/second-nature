import { Fragment, type ReactNode } from 'react'
import { Table } from './Table'

type Block = { t: 'h1' | 'h2' | 'h3' | 'p' | 'quote' | 'pre'; text: string } | { t: 'ul' | 'ol' | 'table'; items: string[] }

/** Lines into blocks: # headings, - and 1. lists, > quotes, | tables |, ``` code ```, paragraphs. */
function blocks(text: string): Block[] {
  const out: Block[] = []
  let para: string[] = []
  let code: string[] | null = null
  const flush = () => { if (para.length) out.push({ t: 'p', text: para.join(' ') }); para = [] }
  for (const raw of text.replace(/\r/g, '').split('\n')) {
    const line = raw.trim()
    if (code) { if (line.startsWith('```')) { out.push({ t: 'pre', text: code.join('\n') }); code = null } else code.push(raw); continue }
    if (line.startsWith('```')) { flush(); code = []; continue }
    const h = line.match(/^(#{1,3})\s+(.*)$/)
    const li = line.match(/^[-*•]\s+(.*)$/)
    const ol = line.match(/^\d+[.)]\s+(.*)$/)
    if (!line) { flush(); continue }
    if (h) { flush(); out.push({ t: (['h1', 'h2', 'h3'] as const)[h[1].length - 1], text: h[2] }); continue }
    if (li || ol) {
      flush()
      const t = li ? 'ul' : 'ol'
      const last = out[out.length - 1]
      if (last && last.t === t) last.items.push((li ?? ol)![1])
      else out.push({ t, items: [(li ?? ol)![1]] })
      continue
    }
    if (line.startsWith('> ')) { flush(); out.push({ t: 'quote', text: line.slice(2) }); continue }
    if (line.startsWith('|') && line.endsWith('|')) {
      flush()
      const last = out[out.length - 1]
      if (/^\|[\s:|-]+\|$/.test(line)) continue // the rule under a table's head
      if (last && last.t === 'table') last.items.push(line)
      else out.push({ t: 'table', items: [line] })
      continue
    }
    para.push(line)
  }
  flush()
  if (code) out.push({ t: 'pre', text: code.join('\n') })
  return out
}

/** **bold** and `code` inside a line; everything else as written. */
function inline(s: string): ReactNode {
  return s.split(/(\*\*[^*]+\*\*|`[^`]+`)/).map((part, i) =>
    part.startsWith('**') && part.endsWith('**') && part.length > 4 ? <b key={i}>{part.slice(2, -2)}</b>
      : part.startsWith('`') && part.endsWith('`') && part.length > 2 ? <code key={i}>{part.slice(1, -1)}</code>
        : <Fragment key={i}>{part}</Fragment>)
}

/** A write-up as a page: real headings, lists and paragraphs, at a reading measure. */
export function Doc({ text }: { text: string }) {
  return (
    <article className="k-doc">
      {blocks(text).map((b, i) => {
        if (b.t === 'table') {
          const [head, ...rows] = b.items.map((l) => l.slice(1, -1).split('|').map((c) => c.trim()))
          return <Table key={i} columns={head} rows={rows} />
        }
        if ('items' in b) {
          const L = b.t
          return <L key={i}>{b.items.map((x, j) => <li key={j}>{inline(x)}</li>)}</L>
        }
        if (b.t === 'quote') return <blockquote key={i}>{inline(b.text)}</blockquote>
        if (b.t === 'pre') return <pre key={i}>{b.text}</pre>
        const T = b.t
        return <T key={i}>{inline(b.text)}</T>
      })}
    </article>
  )
}

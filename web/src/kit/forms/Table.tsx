/** Comma-separated text into rows (quoted cells, doubled quotes, line breaks in quotes). */
export function parseCsv(text: string, max = 200): string[][] {
  const rows: string[][] = []
  let row: string[] = [], cell = '', quoted = false
  for (let i = 0; i < text.length && rows.length <= max; i++) {
    const c = text[i]
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++ } else if (c === '"') quoted = false
      else cell += c
    } else if (c === '"') quoted = true
    else if (c === ',' || c === '\t') { row.push(cell); cell = '' }
    else if (c === '\n' || c === '\r') {
      if (c === '\r' && text[i + 1] === '\n') i++
      row.push(cell); cell = ''
      if (row.some((x) => x !== '')) rows.push(row)
      row = []
    } else cell += c
  }
  if (cell || row.length) { row.push(cell); if (row.some((x) => x !== '')) rows.push(row) }
  return rows
}

/** Rows of figures as a table: the head row, then the rest. */
export function Table({ columns, rows }: { columns: string[]; rows: string[][] }) {
  const num = (s: string) => /^[-+]?[$€£]?\s?[\d.,]+%?$/.test(s.trim())
  return (
    <div className="k-table" data-testid="result-table">
      <table>
        <thead><tr>{columns.map((c, i) => <th key={i}>{c}</th>)}</tr></thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>{columns.map((_, j) => <td key={j} data-num={num(r[j] ?? '') || undefined}>{r[j] ?? ''}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

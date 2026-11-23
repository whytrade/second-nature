// A result shown as the thing it is: the form a run declared (backend/engine/forms.py), or
// the files it made by their content type, or its words as a page. Never a block of text
// to analyse when the thing itself can be shown.
import { useEffect, useState } from 'react'
import { Diff } from './Diff'
import { Doc } from './Doc'
import { Email, type EmailForm } from './Email'
import { Pictures, Play } from './Media'
import { Plan, type PlanForm } from './Plan'
import { Table, parseCsv } from './Table'

export type Form =
  | EmailForm
  | { kind: 'document' | 'answer' | 'diff'; text: string }
  | { kind: 'table'; columns: string[]; rows: string[][] }
export type FileRef = { id: string; title: string; mime: string | null; url: string | null; kind?: string }

const TEXT_MAX = 200_000
const cache = new Map<string, string>()

/** A text file's words (first 200 KB), fetched once. */
function useText(url: string | null) {
  const [text, setText] = useState<string | null>(() => (url ? cache.get(url) ?? null : null))
  useEffect(() => {
    if (!url || cache.has(url)) return
    let live = true
    fetch(url, { credentials: 'include' })
      .then((r) => (r.ok ? r.text() : ''))
      .then((t) => { const s = t.slice(0, TEXT_MAX); cache.set(url, s); if (live) setText(s) })
      .catch(() => { if (live) setText('') })
    return () => { live = false }
  }, [url])
  return url ? cache.get(url) ?? text : null
}

const isText = (f: FileRef) => !!f.mime && (f.mime.startsWith('text/') || /json|markdown|x-diff|x-patch/.test(f.mime))
const isTable = (f: FileRef) => /csv|tab-separated/.test(f.mime ?? '') || /\.(csv|tsv)$/i.test(f.title)
const isDiff = (f: FileRef) => /x-diff|x-patch/.test(f.mime ?? '') || /\.(diff|patch)$/i.test(f.title)

function FileWords({ f }: { f: FileRef }) {
  const text = useText(f.url)
  if (text == null) return null
  if (isTable(f)) {
    const [head, ...rows] = parseCsv(text)
    return head ? <Table columns={head} rows={rows} /> : null
  }
  if (isDiff(f)) return <Diff text={text} />
  return <Doc text={text} />
}

/** What a result is, shown as itself. Files first (what was made), then the declared form,
 *  then its words. A short answer reads as an answer. */
export function Result({ form, files, text, plan, planBase, onPlan }: {
  form?: Form | null; files?: FileRef[]; text?: string | null
  /** a plan, its steps as rows; with `onPlan` a step's settings can be changed */ plan?: PlanForm | null; planBase?: PlanForm; onPlan?: (p: PlanForm) => void
}) {
  const made = (files ?? []).filter((f) => f.url)
  const pics = made.filter((f) => f.mime?.startsWith('image/'))
  const video = made.find((f) => f.mime?.startsWith('video/'))
  const sound = made.find((f) => f.mime?.startsWith('audio/'))
  const words = made.find(isText)
  let shown
  if (plan) shown = <Plan plan={plan} base={planBase} onChange={onPlan} />
  else if (video) shown = <Play url={video.url!} />
  else if (pics.length) shown = <Pictures urls={pics.map((p) => p.url!)} />
  else if (sound) shown = <Play url={sound.url!} sound />
  else if (form?.kind === 'email') shown = <Email {...form} />
  else if (form?.kind === 'table') shown = <Table columns={form.columns} rows={form.rows} />
  else if (form?.kind === 'diff') shown = <Diff text={form.text} />
  else if (form?.kind === 'answer') shown = <p className="k-answer">{form.text}</p>
  else if (form?.kind === 'document' && form.text) shown = <Doc text={form.text} />
  else if (words) shown = <FileWords f={words} />
  else if (text && text.length <= 240 && !text.includes('\n')) shown = <p className="k-answer">{text}</p>
  else if (text) shown = <Doc text={text} />
  else return null
  return <div className="k-result" data-testid="result-body">{shown}</div>
}

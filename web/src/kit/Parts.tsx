// The drawing board (/parts): every kit part, live, in every state, with the seed's own
// words, and every form a result is shown in (kit/forms). Linked nowhere yet.
import { useState } from 'react'
import { api } from '../api/client'
import type { Home } from '../api/types'
import { usePoll } from '../lib/poll'
import { useToast } from '../lib/toast'
import { Button } from './Button'
import { Field } from './Field'
import { Result, type FileRef } from './forms/Result'
import type { PlanForm } from './forms/Plan'
import { Page } from './Page'
import { Pick } from './Pick'
import { Row } from './Row'
import { Section } from './Section'
import { Sheet } from './Sheet'

export default function Parts() {
  const toast = useToast()
  const { data } = usePoll<Home>('home', api.home)
  const projects = [...new Set((data?.needs_you ?? []).map((i) => (i.type === 'stale' ? i.task.project.name : i.proposal.project?.name)).filter(Boolean) as string[])]
  const video = (data?.results ?? []).find((r) => r.mime?.startsWith('video/') && r.task)
  const [open, setOpen] = useState<string | null>('sheet')
  const [height, setHeight] = useState('720')
  const [format, setFormat] = useState('mp4')
  const [project, setProject] = useState<string | null>('Spring Launch Film')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [shown, setShown] = useState<Set<string>>(() => new Set(['Email', 'Page', 'Pictures', 'Video', 'Table', 'Diff', 'Answer', 'Plan', 'Sound']))
  const flip = (k: string) => setShown((o) => { const n = new Set(o); if (n.has(k)) n.delete(k); else n.add(k); return n })
  const results = data?.results ?? []
  const file = (pred: (r: FileRef) => boolean) => results.filter((r) => r.url && pred(r))
  const pics = [...file((r) => !!r.mime?.startsWith('image/')), ...results.filter((r) => r.thumb_url && r.mime?.startsWith('video/')).map((r) => ({ ...r, mime: 'image/jpeg', url: r.thumb_url }))]
  const plan = (data?.needs_you ?? []).find((i) => i.type === 'proposal' && i.proposal.kind === 'plan')
  const forms: [string, string, React.ReactNode][] = [
    ['Email', 'Cut moves to Friday', <Result form={{ kind: 'email', to: ['Client'], subject: 'Cut moves to Friday', body: 'Hi,\n\nThe graded master is in; the cut moves to Friday so the captions can be burned in.\n\nThanks' }} />],
    ['Page', 'Three peer studio sites', <Result form={{ kind: 'document', text: '# Three peer studio sites\n\n| Site | Pages checked | Average weight | Case studies |\n|---|---|---|---|\n| Peer A | 8 | 1.1 MB | yes, video first |\n| Peer B | 6 | 1.9 MB | stills only |\n| Peer C | 9 | 1.2 MB | yes, with credits |\n\nAverage **1.4 MB** per page.\n\n## What to take\n\n- Lead with documentary work\n- Keep pages under 1 MB' }} />],
    ['Pictures', `${pics.length} pictures`, <Result files={pics.slice(0, 3)} />],
    ['Video', video?.title ?? 'graded-master-1080p.mp4', <Result files={video ? [video] : []} />],
    ['Sound', video?.title ?? 'graded-master-1080p.mp4', video?.url ? <Result files={[{ ...video, mime: 'audio/mp4' }]} /> : null],
    ['Table', 'page-weights.csv', <Result files={file((r) => /csv/.test(r.mime ?? '') || r.title.endsWith('.csv')).slice(0, 1)} />],
    ['Diff', 'release-notes.md', <Result form={{ kind: 'diff', text: '--- a/release-notes.md\n+++ b/release-notes.md\n@@ -1,3 +1,4 @@\n # Release notes\n \n - Teaser cut delivered\n+- Final mix moves to Friday\n' }} />],
    ['Answer', 'When does the music licence end?', <Result form={{ kind: 'answer', text: 'The licence covers broadcast and organic web only; paid placements start May 2.' }} />],
    ['Plan', plan?.type === 'proposal' ? plan.proposal.title : 'Plan', plan?.type === 'proposal' ? <Result plan={plan.proposal.payload as PlanForm} /> : null],
  ]
  const say = (m: string) => () => toast.show(m)
  const toggle = (k: string) => setOpen((o) => (o === k ? null : k))
  const resize = () => { setBusy(true); window.setTimeout(() => { setBusy(false); toast.show(`Resize to ${height}p ${format}: a sample, nothing ran`) }, 1200) }

  return (
    <>
      <Page title="Parts" testid="kit-parts" onFiles={(f) => toast.show(`${f.length} file${f.length === 1 ? '' : 's'} dropped: a sample, nothing kept`)}>
        <Section title="Row" mark="list" count={6}>
          <Row mark="blocker" tone="red" title="Licensed music track not cleared for the final mix" facts={['Spring Launch Film', '8d']} verb={{ label: 'Accept', run: say('Accept: a sample') }} onOpen={() => toggle('a')} open={open === 'a'}>
            <Sheet text="The mix can't be finalised until the licence covers broadcast and paid social." verbs={[{ label: 'Accept', run: say('Accept: a sample') }, { label: 'Dismiss', run: () => setOpen(null) }]} />
          </Row>
          <Row mark={null} focused title="Burn captions in, or ship a sidecar file?" facts={['Spring Launch Film', '2d']} verb={{ label: 'Answer', run: () => toggle('b') }} onOpen={() => toggle('b')} open={open === 'b'}>
            <Sheet text="Paid social autoplays muted; some platforms reject burned-in text on ads." verbs={[{ label: 'Answer', run: say('Answer: a sample') }, { label: 'Dismiss', run: () => setOpen(null) }]}>
              <Pick options={['Burn in', 'Sidecar .srt', 'Both']} value="Burn in" onChange={say('Pick: a sample')} />
            </Sheet>
          </Row>
          <Row state="running" title="Transcode master to 1080p mp4" facts={['Spring Launch Film', 'encoding 42%']} onOpen={() => toggle('c')} open={open === 'c'}>
            <Sheet text="ffmpeg: 3840×2160 → 1920×1080 h264" details={[{ label: 'Task', value: 'SLF-5' }, { label: 'Stage', value: 'run' }]} />
          </Row>
          <Row state="waiting" title="Collect client logo permissions" facts={['Website Refresh', 'on the client', '4d']} />
          <Row state="done" title="Export captions file" facts={['Spring Launch Film', '14:02']} />
          <Row state="failed" title="Mix the final score" facts={['Spring Launch Film', 'licence not cleared']} />
          <Row mark={null} title="9 more" onOpen={say('More: a sample')} />
        </Section>

        <Section title="Sheet" mark="eye">
          <Row state="done" title={video?.title ?? 'graded-master-1080p.mp4'} facts={[video?.project?.name ?? 'Spring Launch Film', video?.summary]} open={open === 'sheet'} onOpen={() => toggle('sheet')}>
            <Sheet
              video={video?.url}
              text="Graded master, delivered at 1080p for the web cut."
              details={[{ label: 'Task', value: video?.task?.ref ?? 'SLF-5' }, { label: 'From', value: 'Made here' }]}
              verbs={[{ label: 'Accept', run: say('Accept: a sample') }, { label: 'Send back', run: say('Send back: a sample') }]}
            />
          </Row>
        </Section>

        <Section title="Field, Pick, Button" mark="sliders" control={<Button onFiles={(f) => toast.show(`${f.length} chosen: a sample, nothing kept`)}>Add files</Button>}>
          <Sheet verbs={[{ label: 'Resize', run: resize, busy }, { label: 'Cancel', run: () => { setHeight('720'); setFormat('mp4'); setProject('Spring Launch Film'); setNote('') } }]}>
            <Field label="Height" type="number" value={height} onChange={setHeight} min={72} max={4320} step={1} />
            <Pick label="Format" options={['mp4', 'webm']} value={format} onChange={setFormat} />
            <Pick label="Project" options={[...new Set([...projects, 'Spring Launch Film', 'Website Refresh', 'Podcast Season 2', 'Weekly social cuts', 'Inbox'])]} value={project} onChange={setProject} />
            <Field label="Note" value={note} onChange={setNote} placeholder="What to change" />
          </Sheet>
          <Sheet verbs={[{ label: 'Publish', run: say('Publish'), disabled: true }, { label: 'Resizing', run: say('Busy'), busy: true }]} />
        </Section>

        <Section title="Section" mark="inbox" count={0} empty="Nothing running." control={<Button onClick={say('Hand over: a sample')}>Hand over 2</Button>} />

        <Section title="Results, as themselves" mark="file">
          {forms.filter(([, , node]) => node).map(([kind, title, node]) => (
            <Row key={kind} mark={null} title={title} facts={[kind]} open={shown.has(kind)} onOpen={() => flip(kind)}>
              <Sheet show={node} verbs={kind === 'Plan' || kind === 'Answer' ? [] : [{ label: kind === 'Email' ? 'Send' : 'Accept', run: say(`${kind}: a sample`) }]} />
            </Row>
          ))}
        </Section>
      </Page>
    </>
  )
}

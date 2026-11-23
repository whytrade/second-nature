import { useState } from 'react'
import { Field } from '../Field'
import { Row } from '../Row'
import { Sheet } from '../Sheet'

type Step = { title: string; who?: string | null; day?: string | null; spec?: { tool?: string; args?: Record<string, unknown> } }
export type PlanForm = { milestones?: { name: string; tasks?: Step[] }[] }

/** A size a step's title names follows its edited height ("…1080p…" → "…720p…"). */
const retitle = (title: string, from: unknown, to: unknown) =>
  from == null || to == null || String(from) === String(to) || String(to) === '' ? title
    : title.replace(new RegExp(`\\b${String(from).replace(/[^\w]/g, '')}p\\b`, 'g'), `${to}p`)

/** A plan as its steps: one row each, its milestone as the fact. With `onChange` a step that
 *  runs a tool opens to its settings, each a Field; what is typed changes the plan. */
export function Plan({ plan, base, onChange }: { plan: PlanForm; base?: PlanForm; onChange?: (p: PlanForm) => void }) {
  const [open, setOpen] = useState<string | null>(null)
  const set = (mi: number, ti: number, k: string, v: string) => {
    const next: PlanForm = JSON.parse(JSON.stringify(plan))
    const args = next.milestones![mi].tasks![ti].spec!.args!
    args[k] = typeof args[k] === 'number' && v.trim() !== '' && !Number.isNaN(Number(v)) ? Number(v) : v
    onChange?.(next)
  }
  return (
    <div data-testid="result-plan">
      {(plan.milestones ?? []).map((m, mi) => (m.tasks ?? []).map((t, ti) => {
        const key = `${mi}:${ti}`
        const args = t.spec?.args && onChange ? Object.entries(t.spec.args).filter(([, v]) => ['string', 'number'].includes(typeof v)) : []
        const was = base?.milestones?.[mi]?.tasks?.[ti]
        return (
          <Row key={key} testid="plan-task" title={retitle(t.title, was?.spec?.args?.height, t.spec?.args?.height)}
            facts={[m.name, t.who ?? t.day ?? null]} open={open === key}
            onOpen={args.length ? () => setOpen((o) => (o === key ? null : key)) : undefined}>
            <Sheet>
              {args.map(([k, v]) => (
                <Field key={k} label={k} type={typeof v === 'number' ? 'number' : 'text'} value={String(v)} testid={`arg-${k}`}
                  onChange={(x) => set(mi, ti, k, x)} />
              ))}
            </Sheet>
          </Row>
        )
      }))}
    </div>
  )
}

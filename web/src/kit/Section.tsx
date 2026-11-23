import { Children, type ReactNode } from 'react'
import type { GlassTone } from '../components/glass/Glass'
import { Mark } from './Mark'
import './kit.css'

/** A group of rows under a head: a mark, a name, how many (when any), and at most one
 *  control (a Button). With no rows it says `empty` in plain words. `busy` while its rows are still coming. */
export function Section({ title, mark, tone, count, control, empty, busy, children, testid }: {
  title: string; mark?: string; tone?: GlassTone; count?: number; control?: ReactNode; empty?: string; busy?: boolean; children?: ReactNode; testid?: string
}) {
  const has = Children.toArray(children).length > 0
  return (
    <section className="k-sec" aria-label={title} aria-busy={busy || undefined} data-mark={mark ? true : undefined} data-testid={testid}>
      <div className="k-sec-head">
        {mark && <Mark name={mark} tone={tone} size={20} />}
        <h2>{title}</h2>
        {count ? <span className="k-n">{count}</span> : null}
        {control}
      </div>
      {has ? children : empty ? <p className="k-empty">{empty}</p> : null}
    </section>
  )
}

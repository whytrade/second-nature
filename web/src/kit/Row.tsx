import { isValidElement, type HTMLAttributes, type ReactElement, type ReactNode } from 'react'
import type { GlassTone } from '../components/glass/Glass'
import { Button, type Verb } from './Button'
import { Mark, type State } from './Mark'
import './kit.css'

/** One thing in a list: mark · title · a few facts · at most one verb. With `onOpen` it
 *  opens, and its children (a Sheet) show under it. A state other than idle replaces the
 *  mark. `mark={null}` keeps the mark's place empty so titles line up with marked rows; an
 *  element is a mark of its own (a person in their colour, a logo), drawn in that place.
 *  The verb is quiet until the row is the one in focus; an open row's verbs are its Sheet's.
 *  A sheet that can have nothing to show says so (`opens(props)` on its component): its row
 *  then does not open, and still takes the focus when it has a menu. */
export function Row({ mark, tone, state = 'idle', title, facts, verb, open, onOpen, focused, testid, attrs, children }: {
  mark?: string | ReactElement | null; tone?: GlassTone; state?: State; title: ReactNode; facts?: ReactNode[]
  verb?: Verb; open?: boolean; onOpen?: () => void; focused?: boolean; testid?: string; children?: ReactNode
  /** what the app around it needs on the row itself: data-* ids, its context menu */
  attrs?: HTMLAttributes<HTMLDivElement> & Record<`data-${string}`, string | undefined>
}) {
  const shut = isValidElement(children) && (children.type as Opens).opens?.(children.props) === false
  const toggle = shut ? undefined : onOpen
  const isOpen = !shut && !!open
  const gutter = state !== 'idle' || mark !== undefined
  const shown = (facts ?? []).filter((f) => f !== null && f !== undefined && f !== '' && f !== false).slice(0, 3)
  const inner = (
    <>
      <span>{title}</span>
      {shown.length > 0 && <span className="k-facts">{shown.map((f, i) => <span key={i}>{f}</span>)}</span>}
    </>
  )
  return (
    <div className="k-row" data-state={state === 'idle' ? undefined : state} data-open={isOpen || undefined} data-focus={focused || undefined} data-mark={gutter || undefined} data-testid={testid} {...attrs}>
      <div className="k-row-head">
        {state !== 'idle' ? <Mark state={state} /> : typeof mark === 'string' ? <Mark name={mark} tone={tone} /> : mark ? <span className="k-mark">{mark}</span> : gutter ? <span className="k-mark" /> : null}
        {toggle
          ? <button type="button" className="k-row-t" aria-expanded={isOpen} onClick={toggle} data-testid="row-title">{inner}</button>
          : attrs && 'data-menu' in attrs
            ? <div className="k-row-t" tabIndex={0} data-testid="row-title">{inner}</div>
            : <div className="k-row-t">{inner}</div>}
        {verb && !(isOpen && children) && <Button primary={focused} busy={verb.busy} disabled={verb.disabled} onClick={verb.run} testid={verb.testid}>{verb.label}</Button>}
      </div>
      {isOpen && children}
    </div>
  )
}

type Opens = { opens?: (props: unknown) => boolean }

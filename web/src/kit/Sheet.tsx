import { Children, Fragment, type ReactNode } from 'react'
import { Button, type Verb } from './Button'
import './kit.css'

export type Detail = { label: string; value: ReactNode; testid?: string }

/** An opened thing: what it is (`show`: a result as itself, kit/forms; or a video, a
 *  picture, its words, a few labelled details), anything asked before its verb (Fields and
 *  Picks as children), and one or two verbs: the first is the thing to do, the second the
 *  way out. */
export function Sheet({ show, video, image, text, details, verbs, children, testid }: {
  show?: ReactNode; video?: string | null; image?: string | null; text?: string | null; details?: Detail[]; verbs?: Verb[]; children?: ReactNode; testid?: string
}) {
  const asked = Children.toArray(children)
  return (
    <div className="k-sheet" data-testid={testid}>
      {show}
      {video && <video className="k-media" src={video} controls preload="metadata" playsInline />}
      {image && <img className="k-media" src={image} alt="" loading="lazy" />}
      {text && <p className="k-text">{text}</p>}
      {details && details.length > 0 && (
        <dl className="k-details">
          {details.map((d) => <Fragment key={d.label}><dt>{d.label}</dt><dd data-testid={d.testid}>{d.value}</dd></Fragment>)}
        </dl>
      )}
      {asked.length > 0 && <div className="k-form">{asked}</div>}
      {verbs && verbs.length > 0 && (
        <div className="k-verbs">
          {verbs.slice(0, 2).map((v, i) => (
            <Button key={v.label} primary={i === 0 && !v.quiet} busy={v.busy} disabled={v.disabled} onClick={v.run} testid={v.testid}>{v.label}</Button>
          ))}
        </div>
      )}
    </div>
  )
}

import { useLayoutEffect, useRef, type ReactNode } from 'react'
import './kit.css'

export type Option = { value: string; label: string }

/** Where each named chooser's raised piece last sat: [left, width]. */
const last = new Map<string, [number, number]>()

/** One chooser. A few options sit side by side; many become a list to open. */
export function Pick({ label, options, value, onChange, disabled, testid }: {
  label?: ReactNode; options: (Option | string)[]; value: string | null; onChange: (v: string) => void; disabled?: boolean; testid?: string
}) {
  const opts = options.map((o) => (typeof o === 'string' ? { value: o, label: o } : o))
  const few = opts.length <= 4 && opts.every((o) => o.label.length <= 24)
  // the chosen one is a single raised piece: it is placed under the choice, and slides when
  // the choice changes (not on first show, and it follows a change of size)
  const group = useRef<HTMLSpanElement>(null)
  const on = useRef<HTMLElement>(null)
  useLayoutEffect(() => {
    const g = group.current, o = on.current
    if (!g || !o) return
    const place = () => {
      const b = g.querySelector<HTMLElement>('[aria-checked="true"]')
      o.style.opacity = b ? '1' : '0'
      if (!b) return
      o.style.transform = `translateX(${b.offsetLeft}px)`; o.style.width = `${b.offsetWidth}px`
      if (testid) last.set(testid, [b.offsetLeft, b.offsetWidth])
    }
    // the same chooser shown again on the next page (tabs) starts where it was, then slides
    const was = testid ? last.get(testid) : undefined
    if (was && !o.hasAttribute('data-moves')) {
      o.style.transform = `translateX(${was[0]}px)`; o.style.width = `${was[1]}px`
      void o.offsetWidth
      o.setAttribute('data-moves', '')
    }
    place()
    const settled = requestAnimationFrame(() => o.setAttribute('data-moves', ''))
    const seen = new ResizeObserver(place)
    seen.observe(g)
    return () => { cancelAnimationFrame(settled); seen.disconnect() }
  }, [value, opts.length, testid])
  const control = few ? (
    <span className="k-pick" role="radiogroup" aria-label={typeof label === 'string' ? label : undefined} ref={group}>
      <i className="k-pick-on" ref={on} aria-hidden />
      {opts.map((o) => (
        <button key={o.value} type="button" role="radio" aria-checked={o.value === value} disabled={disabled} onClick={() => onChange(o.value)}
          data-testid={testid ? `${testid}-${o.value}` : undefined}>
          {o.label}
        </button>
      ))}
    </span>
  ) : (
    <select className="k-input" value={value ?? ''} disabled={disabled} onChange={(e) => onChange(e.target.value)} data-testid={testid}>
      {value == null && <option value="" disabled />}
      {opts.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  )
  if (!label) return control
  // a group of buttons is not one labelable control: its words name it instead
  return few ? <div className="k-field">{label}{control}</div> : <label className="k-field">{label}{control}</label>
}

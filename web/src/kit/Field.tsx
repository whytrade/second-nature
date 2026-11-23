import type { ReactNode, Ref } from 'react'
import './kit.css'

/** One text input: a word, a number, a day, a secret (a key), or a few lines. `onEnter` runs on Enter (one line only).
 *  `end` puts a few Buttons inside the field, at its end (the page's one bar). */
export function Field({ label, value, onChange, placeholder, type = 'text', lines = 1, min, max, step, onEnter, disabled, end, testid, inputRef, describe }: {
  label?: ReactNode; value: string; onChange: (v: string) => void; placeholder?: string
  type?: 'text' | 'number' | 'date' | 'password'; lines?: number; min?: number; max?: number; step?: number | 'any'
  onEnter?: () => void; disabled?: boolean; end?: ReactNode; testid?: string; inputRef?: Ref<HTMLInputElement>; describe?: string
}) {
  const input = lines > 1
    ? <textarea className="k-input" rows={lines} value={value} placeholder={placeholder} disabled={disabled} onChange={(e) => onChange(e.target.value)}
        aria-label={label ? undefined : describe ?? placeholder} data-testid={testid} />
    : (
      <input
        ref={inputRef} className="k-input" type={type} value={value} placeholder={placeholder} disabled={disabled} min={min} max={max} step={step}
        aria-label={label ? undefined : describe ?? placeholder} data-testid={testid}
        autoComplete={type === 'password' ? 'new-password' : undefined} spellCheck={type === 'password' ? false : undefined}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && onEnter) { e.preventDefault(); onEnter() }
          if (e.key === 'Escape') (e.target as HTMLInputElement).blur()
        }}
      />
    )
  if (end) return <div className="k-bar">{input}{end}</div>
  if (!label) return input
  return <label className="k-field">{label}{input}</label>
}

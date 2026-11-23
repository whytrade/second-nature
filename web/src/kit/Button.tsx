import type { ReactNode } from 'react'
import './kit.css'

/** A verb as data: what a Row or a Sheet offers. Its label is the verb itself ("Accept"). `quiet`: never the blue one (Cancel). */
export type Verb = { label: string; run: () => void; busy?: boolean; disabled?: boolean; testid?: string; quiet?: boolean }

/** The one button. `primary` for the one thing to do; quiet otherwise. `busy` while its
 *  work runs. `onFiles` makes it the way to choose files (dropping on a Page is the other). */
export function Button({ children, onClick, primary, busy, disabled, onFiles, label, testid, pressed }: {
  children: ReactNode; onClick?: () => void; primary?: boolean; busy?: boolean; disabled?: boolean
  onFiles?: (files: File[]) => void; label?: string; testid?: string; pressed?: boolean
}) {
  const cls = `k-btn${primary ? ' k-primary' : ''}`
  if (onFiles) {
    return (
      <label className={cls} aria-disabled={disabled || undefined} aria-busy={busy || undefined} data-testid={testid}>
        {children}
        <input type="file" multiple disabled={disabled || busy} onChange={(e) => { const f = [...(e.target.files ?? [])]; e.target.value = ''; if (f.length) onFiles(f) }} />
      </label>
    )
  }
  return (
    <button
      type="button" className={cls} disabled={disabled} aria-busy={busy || undefined} aria-label={label} title={label}
      aria-pressed={pressed} data-testid={testid}
      onClick={(e) => { e.stopPropagation(); if (!busy) onClick?.() }}
    >
      {children}
    </button>
  )
}

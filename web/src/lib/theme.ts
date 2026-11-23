import { useEffect, useState } from 'react'

export type ThemePref = 'system' | 'dark' | 'light'
const KEY = 'sn-theme'

function read(): ThemePref {
  try {
    const v = localStorage.getItem(KEY)
    if (v === 'dark' || v === 'light') return v
  } catch { /* storage blocked */ }
  return 'system'
}

function apply(p: ThemePref) {
  const el = document.documentElement
  if (p === 'system') delete el.dataset.theme
  else el.dataset.theme = p
}

const listeners = new Set<(p: ThemePref) => void>()

export function setTheme(p: ThemePref) {
  try {
    if (p === 'system') localStorage.removeItem(KEY)
    else localStorage.setItem(KEY, p)
  } catch { /* storage blocked */ }
  apply(p)
  listeners.forEach((l) => l(p))
}

export function effectiveTheme(p: ThemePref): 'dark' | 'light' {
  if (p !== 'system') return p
  return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
}

export function useTheme() {
  const [pref, setPref] = useState<ThemePref>(read)
  useEffect(() => {
    listeners.add(setPref)
    return () => { listeners.delete(setPref) }
  }, [])
  return {
    pref,
    effective: effectiveTheme(pref),
    set: setTheme,
    toggle: () => setTheme(effectiveTheme(pref) === 'dark' ? 'light' : 'dark'),
  }
}

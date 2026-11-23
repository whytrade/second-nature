import { useEffect, useRef } from 'react'

const isTyping = (t: EventTarget | null) => {
  const el = t as HTMLElement | null
  if (!el) return false
  const tag = el.tagName
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable
}

/**
 * Bind single keys ("j", "ArrowDown", "?") and two-key sequences ("g h").
 * Ignored while typing in a field and when a modifier (ctrl/meta/alt) is held.
 */
export function useHotkeys(map: Record<string, (e: KeyboardEvent) => void>, enabled = true) {
  const ref = useRef(map)
  useEffect(() => { ref.current = map })
  useEffect(() => {
    if (!enabled) return
    let pending: string | null = null
    let timer = 0
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return
      if (isTyping(e.target)) return
      const k = e.key
      const m = ref.current
      if (pending) {
        const seq = `${pending} ${k}`
        pending = null
        window.clearTimeout(timer)
        if (m[seq]) { e.preventDefault(); m[seq](e); return }
      }
      if (Object.keys(m).some((s) => s.startsWith(k + ' '))) {
        pending = k
        timer = window.setTimeout(() => { pending = null }, 900)
        return
      }
      if (m[k]) { e.preventDefault(); m[k](e) }
    }
    window.addEventListener('keydown', onKey)
    return () => { window.removeEventListener('keydown', onKey); window.clearTimeout(timer) }
  }, [enabled])
}

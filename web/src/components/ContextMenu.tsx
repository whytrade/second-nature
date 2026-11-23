// The product's own context menu: one for the whole app, mounted once (App.tsx).
// A thing with verbs spreads `menuOn(...)` on its element, and its menu offers the verbs
// it already has on screen, nothing more. A text field offers Cut, Copy, Paste and Select
// all; selected text offers Copy. Empty space offers nothing. In the desktop app the web
// view's own menu (Back, Reload, Inspect) never shows. In a plain browser the browser's
// own menu stays, except on the product's own things that are not links.
// Keyboard: the menu key or Shift+F10 opens it on what has the focus; arrows, Home, End,
// a letter, Enter, Escape. A long press opens it on a touch screen.
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type MouseEvent as ReactMouseEvent } from 'react'
import { createPortal } from 'react-dom'
import { Check } from 'lucide-react'
import { useToast } from '../lib/toast'
import { inApp, keys, listen } from '../lib/feel'
import { canPaste, probe, readText } from '../lib/clipboard'
import '../styles/feel.css'

export type MenuItem = {
  label: string
  run: () => void
  /** its shortcut, as this computer writes it */ keys?: string
  danger?: boolean
  disabled?: boolean
  /** an item that is on or off */ checked?: boolean
  testid?: string
}
/** Falsy entries drop out, so a verb that only sometimes applies can be written inline. */
export type MenuEntry = MenuItem | 'sep' | false | null | undefined | 0 | ''
type Build = MenuEntry[] | ((el: HTMLElement) => MenuEntry[])
type Item = MenuItem | 'sep'

// ── what a thing offers ──────────────────────────────────────

const claims = new WeakMap<Event, { el: HTMLElement; build: Build }>()

/** Spread on a thing's element: its menu. The innermost thing wins. */
export function menuOn(build: Build) {
  return {
    'data-menu': '',
    onContextMenu: (e: ReactMouseEvent<HTMLElement>) => {
      if (!claims.has(e.nativeEvent)) claims.set(e.nativeEvent, { el: e.currentTarget, build })
    },
  }
}

/** For a row whose verbs are all buttons on it: those buttons, as they are labelled. */
export const menuOnButtons = () => menuOn(fromButtons)

function fromButtons(el: HTMLElement): MenuEntry[] {
  return [...el.querySelectorAll<HTMLButtonElement>('button')]
    .filter((b) => b.closest('[data-menu]') === el && !b.hasAttribute('aria-expanded') && b.getClientRects().length > 0)
    .map((b) => {
      const label = (b.getAttribute('aria-label') || b.textContent || b.title || '').replace(/\s+/g, ' ').trim()
      return label ? { label, disabled: b.disabled, run: () => b.click() } : null
    })
}

type Toaster = { show: (m: string) => void; error: (e: unknown) => void }
let toaster: Toaster = { show: () => {}, error: () => {} }
/** The app's toasts, for verbs run from a menu outside any component. */
export const menuToast: Toaster = { show: (m) => toaster.show(m), error: (e) => toaster.error(e) }

function tidy(xs: MenuEntry[]): Item[] {
  const out: Item[] = []
  for (const x of xs) {
    if (!x) continue
    if (x === 'sep') { if (out.length && out[out.length - 1] !== 'sep') out.push('sep') } else out.push(x)
  }
  while (out[out.length - 1] === 'sep') out.pop()
  return out
}

const nameOf = (el: Element) => (el.getAttribute('aria-label') || el.getAttribute('title') || el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 80)

// ── text fields and selected text ────────────────────────────

type Field = HTMLInputElement | HTMLTextAreaElement | HTMLElement
const TEXTY = new Set(['text', 'search', 'email', 'url', 'tel', 'password', 'number'])
const isInput = (f: Field): f is HTMLInputElement | HTMLTextAreaElement => f instanceof HTMLInputElement || f instanceof HTMLTextAreaElement

function fieldOf(t: Element): Field | null {
  const el = t.closest<HTMLElement>('input, textarea, [contenteditable]')
  if (!el) return null
  if (el instanceof HTMLInputElement) return TEXTY.has(el.type) && !el.disabled ? el : null
  if (el instanceof HTMLTextAreaElement) return el.disabled ? null : el
  return el.isContentEditable ? el : null
}

type Mark = { start: number | null; end: number | null; range: Range | null }
function markOf(f: Field): Mark {
  if (isInput(f)) {
    try { return { start: f.selectionStart, end: f.selectionEnd, range: null } } catch { return { start: null, end: null, range: null } }
  }
  const s = document.getSelection()
  const r = s && s.rangeCount ? s.getRangeAt(0) : null
  return { start: null, end: null, range: r && f.contains(r.commonAncestorContainer) ? r.cloneRange() : null }
}
/** The field has the focus and the selection it had when the menu opened. */
function putBack(f: Field, m: Mark) {
  f.focus({ preventScroll: true })
  if (isInput(f)) {
    if (m.start !== null && m.end !== null) { try { f.setSelectionRange(m.start, m.end) } catch { /* a type without a selection */ } }
  } else if (m.range) {
    const s = document.getSelection()
    s?.removeAllRanges(); s?.addRange(m.range)
  }
}

async function paste(f: Field, m: Mark) {
  const text = await readText()
  if (text === null || !f.isConnected) return
  putBack(f, m)
  // the browser's own insert: the field's change handlers and its undo see a paste
  if (!document.execCommand('insertText', false, text) && isInput(f)) {
    const s = f.selectionStart ?? f.value.length
    f.setRangeText(text, s, f.selectionEnd ?? s, 'end')
    f.dispatchEvent(new Event('input', { bubbles: true }))
  }
}

const readOnly = (f: Field) => isInput(f) && f.readOnly

function fieldItems(f: Field): Item[] {
  const m = markOf(f)
  const input = isInput(f)
  const secret = f instanceof HTMLInputElement && f.type === 'password'
  const value = input ? f.value : (f.textContent ?? '')
  const some = input ? (m.start === null || m.end === null ? !!value : m.end > m.start) : !!m.range && !m.range.collapsed
  const exec = (cmd: 'cut' | 'copy') => () => { putBack(f, m); document.execCommand(cmd) }
  const all = () => {
    f.focus({ preventScroll: true })
    if (input) { f.select(); return }
    const r = document.createRange(); r.selectNodeContents(f)
    const s = document.getSelection(); s?.removeAllRanges(); s?.addRange(r)
  }
  return [
    { label: 'Cut', keys: keys('X'), disabled: readOnly(f) || secret || !some, run: exec('cut'), testid: 'menu-cut' },
    { label: 'Copy', keys: keys('C'), disabled: secret || !some, run: exec('copy'), testid: 'menu-copy' },
    { label: 'Paste', keys: keys('V'), disabled: readOnly(f) || !canPaste(), run: () => void paste(f, m), testid: 'menu-paste' },
    'sep',
    { label: 'Select all', keys: keys('A'), disabled: !value, run: all, testid: 'menu-select-all' },
  ]
}

/** Selected text under the pointer (or, from the keyboard, around the focus). */
function selectionAt(t: Element, x: number, y: number, pointer: boolean): Range | null {
  const s = document.getSelection()
  if (!s || s.isCollapsed || !s.rangeCount || !s.toString().trim()) return null
  const r = s.getRangeAt(0)
  if (pointer) return [...r.getClientRects()].some((b) => x >= b.left - 2 && x <= b.right + 2 && y >= b.top - 2 && y <= b.bottom + 2) ? r.cloneRange() : null
  return t === document.body || s.containsNode(t, true) ? r.cloneRange() : null
}

const copySelection = (r: Range): MenuItem => ({
  label: 'Copy', keys: keys('C'), testid: 'menu-copy',
  run: () => {
    const s = document.getSelection()
    s?.removeAllRanges(); s?.addRange(r)
    if (!document.execCommand('copy')) void navigator.clipboard?.writeText(r.toString()).catch(() => {})
  },
})

// ── the open menu ────────────────────────────────────────────

type Shown = {
  id: number
  items: Item[]
  x: number
  y: number
  /** opened from the keyboard: the top of what it belongs to (it flips above that) */ above?: number
  kbd: boolean
  /** a text field keeps the focus while its menu is open, as with the system's own */ field: Field | null
  /** where the focus goes back to */ back: HTMLElement | null
  name: string
}
let shown: Shown | null = null
let seq = 0
const subs = new Set<() => void>()
const set = (s: Shown | null) => { shown = s; subs.forEach((f) => f()) }
const subscribe = (f: () => void) => { subs.add(f); return () => { subs.delete(f) } }

function close(restore: boolean) {
  const m = shown
  if (!m) return
  set(null)
  m.field?.removeAttribute('aria-activedescendant')
  if (restore && !m.field && m.back?.isConnected) m.back.focus({ preventScroll: true })
}

// ── opening it ───────────────────────────────────────────────

/** Our own contextmenu events (the keyboard's, a long press's); the web view's own for
 *  the same key or touch follows, and is dropped. */
const synthetic = new WeakMap<Event, 'kbd' | 'touch'>()
let synthAt = 0
let synthShown = false
/** A right press of a mouse: the contextmenu after it is the mouse's, never a follow-up. */
let rightDownAt = 0

function onContextMenu(e: MouseEvent) {
  window.clearTimeout(press.timer)
  const how = synthetic.get(e)
  const app = inApp()
  if (!how && Date.now() - synthAt < 800 && rightDownAt < synthAt) { if (synthShown || app) e.preventDefault(); return }
  const t = e.target instanceof Element ? e.target : ((e.target as Node | null)?.parentElement ?? null)
  if (!t) { if (app) e.preventDefault(); return }
  if (t.closest('.cmenu')) { e.preventDefault(); return }
  const claim = claims.get(e)
  const field = fieldOf(t)
  // in a browser a link keeps the browser's menu (open in a new tab, copy the address)
  const mine = !!claim && (app || !t.closest('a[href]'))
  const sel = field ? null : selectionAt(t, e.clientX, e.clientY, how !== 'kbd')
  const build = () => (claim ? (typeof claim.build === 'function' ? claim.build(claim.el) : claim.build) : [])
  let items: Item[] = []
  if (field) { if (app) items = fieldItems(field) }
  else if (sel) { if (app || mine) items = tidy([copySelection(sel), 'sep', ...(mine ? build() : [])]) }
  else if (mine) items = tidy(build())
  if (!items.length) { if (app) e.preventDefault(); return }
  e.preventDefault()
  if (how) synthShown = true

  let x = e.clientX, y = e.clientY, above: number | undefined
  const at: Element = field ?? claim?.el ?? t
  if (how === 'kbd') {
    const r = (sel ?? at).getBoundingClientRect()
    x = r.left + Math.min(16, r.width / 2); y = r.bottom + 2; above = r.top - 2
  }
  const focused = document.activeElement instanceof HTMLElement && document.activeElement !== document.body ? document.activeElement : null
  const id = ++seq
  set({ id, items, x, y, above, kbd: how === 'kbd', field, back: focused ?? (how === 'kbd' && at instanceof HTMLElement ? at : null), name: nameOf(at) })
  // the app may be able to paste after all: it answers in a moment
  if (field && app && !canPaste() && !readOnly(field)) {
    void probe().then((ok) => {
      if (ok && shown?.id === id) set({ ...shown, items: shown.items.map((i) => (i !== 'sep' && i.testid === 'menu-paste' ? { ...i, disabled: false } : i)) })
    })
  }
}

function onKeyOpen(e: KeyboardEvent) {
  if (!(e.key === 'ContextMenu' || (e.shiftKey && e.key === 'F10'))) return
  if (shown) { e.preventDefault(); close(true); return }
  const t = document.activeElement instanceof HTMLElement ? document.activeElement : document.body
  const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, view: window })
  synthetic.set(ev, 'kbd'); synthAt = Date.now(); synthShown = false
  t.dispatchEvent(ev)
  if (ev.defaultPrevented) e.preventDefault()
}

// a long press on a touch screen, where the system does not send its own contextmenu
const press = { timer: 0, x: 0, y: 0 }
let swallowClick = 0
function onPointerDown(e: PointerEvent) {
  window.clearTimeout(press.timer)
  if (e.pointerType === 'mouse' && e.button === 2) rightDownAt = Date.now()
  if (e.pointerType !== 'touch') return
  const t = e.target instanceof Element ? e.target : null
  if (!t?.closest('[data-menu]')) return
  press.x = e.clientX; press.y = e.clientY
  press.timer = window.setTimeout(() => {
    const ev = new MouseEvent('contextmenu', { bubbles: true, cancelable: true, view: window, clientX: press.x, clientY: press.y, button: 2 })
    synthetic.set(ev, 'touch'); synthAt = Date.now(); synthShown = false
    t.dispatchEvent(ev)
    if (ev.defaultPrevented) swallowClick = Date.now()
  }, 520)
}
function onPointerMove(e: PointerEvent) {
  if (e.pointerType === 'touch' && Math.hypot(e.clientX - press.x, e.clientY - press.y) > 10) window.clearTimeout(press.timer)
}
const endPress = () => window.clearTimeout(press.timer)
function onClickAfterPress(e: MouseEvent) {
  if (swallowClick && Date.now() - swallowClick < 900) { e.preventDefault(); e.stopPropagation() }
  swallowClick = 0
}

if (typeof window !== 'undefined') {
  listen(document, 'contextmenu', 'menu.contextmenu', onContextMenu)
  listen(window, 'keydown', 'menu.keydown', onKeyOpen, true)
  listen(window, 'pointerdown', 'menu.pointerdown', onPointerDown, { capture: true, passive: true })
  listen(window, 'pointermove', 'menu.pointermove', onPointerMove, { capture: true, passive: true })
  listen(window, 'pointerup', 'menu.pointerup', endPress, true)
  listen(window, 'pointercancel', 'menu.pointercancel', endPress, true)
  listen(window, 'click', 'menu.click', onClickAfterPress, true)
}

// ── drawing it ───────────────────────────────────────────────

/** Mounted once: draws whichever menu is open. */
export function ContextMenuHost() {
  const toast = useToast()
  useEffect(() => { toaster = toast }, [toast])
  const m = useSyncExternalStore(subscribe, () => shown)
  return m ? <Menu key={m.id} m={m} /> : null
}

function Menu({ m }: { m: Shown }) {
  const ref = useRef<HTMLDivElement>(null)
  const enabled = m.items.flatMap((it, i) => (it !== 'sep' && !it.disabled ? [i] : []))
  const [act, setAct] = useState(m.kbd ? (enabled[0] ?? -1) : -1)
  const actRef = useRef(act)
  useEffect(() => { actRef.current = act })
  const [at, setAt] = useState<{ left: number; top: number; origin: string } | null>(null)
  const base = `cmenu-${m.id}`

  // where it goes: at the pointer, flipped to stay inside the window near its edges
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const w = el.offsetWidth, h = el.offsetHeight, pad = 6
    const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight
    let left = m.x, top = m.y, ox = 'left', oy = 'top'
    if (left + w > vw - pad) { left = m.kbd ? vw - pad - w : m.x - w; ox = 'right' }
    if (top + h > vh - pad) { top = (m.above ?? m.y) - h; oy = 'bottom' }
    setAt({ left: Math.max(pad, Math.min(left, vw - pad - w)), top: Math.max(pad, Math.min(top, vh - pad - h)), origin: `${oy} ${ox}` })
  }, [m])

  // the focus: on the item in use (a text field keeps it and points at the item instead)
  useEffect(() => {
    if (m.field) {
      if (act >= 0) m.field.setAttribute('aria-activedescendant', `${base}-${act}`)
      else m.field.removeAttribute('aria-activedescendant')
      return
    }
    const el = act >= 0 ? document.getElementById(`${base}-${act}`) : ref.current
    el?.focus({ preventScroll: true })
  }, [act, m.field, base])

  useEffect(() => {
    const items = m.items
    const on = items.flatMap((it, i) => (it !== 'sep' && !it.disabled ? [i] : []))
    const move = (d: number) => setAct((a) => {
      if (!on.length) return -1
      const k = on.indexOf(a)
      return on[k < 0 ? (d > 0 ? 0 : on.length - 1) : (k + d + on.length) % on.length]
    })
    const onKey = (e: KeyboardEvent) => {
      const stop = () => { e.preventDefault(); e.stopPropagation() }
      switch (e.key) {
        case 'ArrowDown': stop(); move(1); return
        case 'ArrowUp': stop(); move(-1); return
        case 'Home': case 'PageUp': stop(); setAct(on[0] ?? -1); return
        case 'End': case 'PageDown': stop(); setAct(on[on.length - 1] ?? -1); return
        case 'ArrowLeft': case 'ArrowRight': stop(); return
        case 'Escape': case 'Tab': stop(); close(true); return
        case 'Enter': case ' ': {
          stop()
          const it = items[actRef.current]
          if (it && it !== 'sep' && !it.disabled) { close(true); it.run() }
          return
        }
      }
      if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
        // a letter: the next item that starts with it
        stop()
        const from = on.indexOf(actRef.current)
        const hit = [...on.slice(from + 1), ...on.slice(0, from + 1)].find((i) => (items[i] as MenuItem).label.toLowerCase().startsWith(e.key.toLowerCase()))
        if (hit !== undefined) setAct(hit)
        return
      }
      // anything else (a shortcut) closes the menu and goes on to the page
      if (!['Shift', 'Control', 'Meta', 'Alt', 'ContextMenu', 'F10'].includes(e.key)) close(true)
    }
    const onDown = (e: PointerEvent) => { if (!ref.current?.contains(e.target as Node)) close(false) }
    // the person scrolls the page: the menu would float off what it belongs to
    const onScroll = (e: Event) => { if (!ref.current?.contains(e.target as Node)) close(true) }
    const gone = () => close(true)
    window.addEventListener('keydown', onKey, true)
    window.addEventListener('pointerdown', onDown, true)
    window.addEventListener('wheel', onScroll, { capture: true, passive: true })
    window.addEventListener('touchmove', onScroll, { capture: true, passive: true })
    window.addEventListener('resize', gone)
    window.addEventListener('blur', gone)
    window.addEventListener('popstate', gone)
    return () => {
      window.removeEventListener('keydown', onKey, true)
      window.removeEventListener('pointerdown', onDown, true)
      window.removeEventListener('wheel', onScroll, true)
      window.removeEventListener('touchmove', onScroll, true)
      window.removeEventListener('resize', gone)
      window.removeEventListener('blur', gone)
      window.removeEventListener('popstate', gone)
    }
  }, [m])

  const checks = m.items.some((it) => it !== 'sep' && it.checked !== undefined)
  const choose = (it: MenuItem) => { if (it.disabled) return; close(true); it.run() }
  return createPortal(
    <div
      ref={ref} className={`cmenu${checks ? ' checks' : ''}`} role="menu" aria-label={m.name || undefined} tabIndex={-1} data-testid="context-menu"
      // (placed at the pointer first; moved inside the window before it is drawn)
      style={at ? { left: at.left, top: at.top, transformOrigin: at.origin } : { left: m.x, top: m.y }}
      // a text field keeps its focus and its selection; a press here is not a click on the page
      onMouseDown={(e) => e.preventDefault()}
      onContextMenu={(e) => e.preventDefault()}
      onMouseLeave={() => setAct(-1)}
    >
      {m.items.map((it, i) => (it === 'sep' ? <div key={i} className="cm-sep" role="separator" /> : (
        <div
          key={i} id={`${base}-${i}`} role={it.checked !== undefined ? 'menuitemcheckbox' : 'menuitem'} aria-checked={it.checked}
          aria-disabled={it.disabled || undefined} tabIndex={-1} data-testid={it.testid ?? 'menu-item'}
          className={`cm-item${i === act ? ' on' : ''}${it.danger ? ' danger' : ''}`}
          onMouseMove={() => { if (!it.disabled && actRef.current !== i) setAct(i) }}
          onClick={() => choose(it)}
        >
          {checks && <span className="cm-ck">{it.checked && <Check aria-hidden />}</span>}
          <span className="cm-l">{it.label}</span>
          {it.keys && <span className="cm-k" aria-hidden>{it.keys}</span>}
        </div>
      )))}
    </div>,
    document.body,
  )
}

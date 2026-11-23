// The page as an app, not a web page in a frame. In the desktop app (desktop/) the window
// is a web view on this page, so what a browser does on its own (Back, Reload, find bar,
// links opening windows, dragging pictures, an address autofill list) is the app's
// business here. Everything is decided on this side, so it reaches installed apps
// without an app update. In a plain browser nothing here changes the browser's own ways.
// The context menu is components/ContextMenu.tsx; the clipboard is lib/clipboard.ts.
// The window itself (desktop/src-tauri/src/frame.rs) takes the colour of this page's top,
// and on a Mac its title bar lies over the page; its menu bar's own items arrive here.
import { refresh } from './poll'

type Bridge = {
  call: (cmd: string, args?: Record<string, unknown>) => Promise<unknown>
  /** How the window draws its title bar: over the page (a Mac), or the system's frame above it. */
  frame?: 'overlay' | 'system'
  /** The menu bar's own items (a Mac): the chosen one's word. */
  onMenu?: (fn: (word: string) => void) => Promise<unknown>
}

/** A page-wide listener, added once: a module loaded again (the dev server's live reload)
 *  replaces the handler instead of adding a second listener. */
export function listen<E extends Event>(target: Window | Document, type: string, key: string, fn: (e: E) => void, opts?: AddEventListenerOptions | boolean) {
  const reg = ((window as unknown as { __appFeel?: Record<string, (e: Event) => void> }).__appFeel ??= {})
  const first = !(key in reg)
  reg[key] = fn as (e: Event) => void
  if (first) target.addEventListener(type, (e) => reg[key](e), opts)
}

/** In the desktop app's window: the main window has the app's bridge; every window it
 *  opens (a file in a window of its own) has the web view's own IPC object. */
export const inApp = () => typeof window !== 'undefined' && ('desktopApp' in window || '__TAURI_INTERNALS__' in window)

/** The app's native side, when this window has it. */
export const bridge = (): Bridge | null => (window as unknown as { desktopApp?: Bridge }).desktopApp ?? null

export type Os = 'mac' | 'windows' | 'linux' | 'other'
export const os: Os = (() => {
  if (typeof navigator === 'undefined') return 'other'
  // the most direct answer first: the user-agent data, the platform, then the user agent
  const p = (navigator as Navigator & { userAgentData?: { platform?: string } }).userAgentData?.platform || navigator.platform || navigator.userAgent
  if (/mac|iphone|ipad/i.test(p)) return 'mac'
  if (/win/i.test(p)) return 'windows'
  if (/linux|x11|cros/i.test(p)) return 'linux'
  return 'other'
})()

/** A shortcut as this computer writes it: ⌘C on a Mac, Ctrl+C elsewhere. */
export const keys = (k: string) => (os === 'mac' ? `⌘${k}` : `Ctrl+${k}`)

const FIELD = 'input, textarea, select, [contenteditable]:not([contenteditable="false"])'
const typing = (t: EventTarget | null) => !!(t instanceof Element && t.closest(FIELD))

/** How far back this window's own history goes (the router numbers its entries). */
const depth = () => (history.state as { idx?: number } | null)?.idx ?? 0
/** Back within the app, never past its first page (behind it is the app's own opening screen). */
const back = () => { if (depth() > 0) history.back() }

/** Reload, as an app means it: everything on screen fetched again now. If the page itself
 *  was rebuilt on the server since it loaded, the new one is loaded instead. */
async function quietRefresh() {
  refresh(/./)
  try {
    const html = await (await fetch('/', { cache: 'no-store', credentials: 'same-origin' })).text()
    const served = html.match(/<script[^>]*type="module"[^>]*src="([^"]+)"/)?.[1]
    const mine = [...document.scripts].find((s) => s.type === 'module' && s.getAttribute('src'))?.getAttribute('src')
    if (served && mine && served !== mine) location.reload()
  } catch { /* the server is away: what is on screen stays */ }
}

/** Keys a browser answers on its own that mean nothing in this app (find bar, print, save
 *  page, view source, open file, downloads, history, caret browsing). */
const BROWSER_KEYS = new Set(['f', 'g', 'p', 's', 'u', 'o', 'j', 'h'])

function onKey(e: KeyboardEvent) {
  const mod = os === 'mac' ? e.metaKey : e.ctrlKey
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key
  // Reload: a quiet refresh. Shift (or Ctrl+F5) still loads the page again from scratch.
  if (k === 'F5' || (mod && !e.altKey && k === 'r')) {
    e.preventDefault()
    if (e.shiftKey || (k === 'F5' && e.ctrlKey)) location.reload()
    else void quietRefresh()
    return
  }
  // Back and forward: within the app only.
  if (e.altKey && !e.ctrlKey && !e.metaKey && (k === 'ArrowLeft' || k === 'ArrowRight')) {
    e.preventDefault()
    if (k === 'ArrowLeft') back(); else history.forward()
    return
  }
  // (a Mac's ⌘H hides the app, from its menu bar)
  if (mod && !e.altKey && BROWSER_KEYS.has(k) && !(os === 'mac' && k === 'h')) { e.preventDefault(); return }
  if (k === 'F3' || k === 'F7') { e.preventDefault(); return }
  // Select all outside a field would paint the whole interface blue.
  if (mod && !e.altKey && !e.shiftKey && k === 'a' && !typing(e.target)) e.preventDefault()
}

/** Mouse: the back and forward buttons move within the app; the middle button neither
 *  scrolls the page by itself nor opens a link in another window. */
function onMouseDown(e: MouseEvent) {
  if (e.button === 1 || e.button === 3 || e.button === 4) e.preventDefault()
}
function onMouseUp(e: MouseEvent) {
  if (e.button === 3) { e.preventDefault(); back() }
  else if (e.button === 4) { e.preventDefault(); history.forward() }
}
function onAuxClick(e: MouseEvent) {
  if (e.button !== 0) e.preventDefault()
}

/** A link of this app's own, clicked with Ctrl, ⌘ or Shift: it opens here, as a plain
 *  click does (a browser would make another window of it). */
function onClick(e: MouseEvent) {
  if (e.button !== 0 || !(e.ctrlKey || e.metaKey || e.shiftKey)) return
  const a = e.target instanceof Element ? e.target.closest<HTMLAnchorElement>('a[href]') : null
  if (!a || a.hasAttribute('download') || (a.target && a.target !== '_self')) return
  let url: URL
  try { url = new URL(a.href) } catch { return }
  if (url.origin !== location.origin) return
  e.preventDefault()
  e.stopPropagation()
  a.click()
}

/** Pictures and links are not things to drag out of the app. */
function onDragStart(e: DragEvent) {
  const t = e.target instanceof Element ? e.target : null
  if (!t || t.closest('[draggable="true"]')) return
  if (t instanceof HTMLImageElement || t.closest('a[href]')) e.preventDefault()
}

/** A text box offers no list of what was typed in it before (the web view's form memory).
 *  Fields that say what they hold (an email address, a one-time code) keep it. */
function noFormMemory(e: Event) {
  const t = e.target
  if (t instanceof HTMLInputElement && !t.hasAttribute('autocomplete') && (t.type === 'text' || t.type === 'search')) t.autocomplete = 'off'
  else if (t instanceof HTMLTextAreaElement && !t.hasAttribute('autocomplete')) t.setAttribute('autocomplete', 'off')
}

/** "#rrggbb" for a computed colour that covers what is under it (else null). */
function opaque(css: string): string | null {
  const m = /^rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)$/.exec(css)
  if (!m || (m[4] !== undefined && Number(m[4]) < 1)) return null
  return '#' + [m[1], m[2], m[3]].map((v) => Number(v).toString(16).padStart(2, '0')).join('')
}

/** The colour at the window's top left: the first background there that covers. */
function topColor(): string | null {
  for (let el = document.elementFromPoint(1, 1); el; el = el.parentElement) {
    const c = opaque(getComputedStyle(el).backgroundColor)
    if (c) return c
  }
  return opaque(getComputedStyle(document.body).backgroundColor) ?? opaque(getComputedStyle(document.documentElement).backgroundColor)
}

/** The window's frame takes the colour under its title bar: told when it changes (light
 *  and dark, the page's own layout, the window's width). An app from before this has no
 *  such call: asked once, then left alone. */
let toned = ''
let toneOff = false
let toneSoon = 0
function tone(again = false) {
  const b = bridge()
  if (!b || toneOff) return
  // after what changed has been laid out (a timeout, not a frame: a window that is hidden
  // or minimised draws no frames, and its frame is still seen)
  clearTimeout(toneSoon)
  toneSoon = window.setTimeout(() => {
    const bar = topColor()
    if (!bar || (bar === toned && !again)) return
    toned = bar
    b.call('window_tone', { bar }).catch(() => { toneOff = true })
  }, 0)
}

function watchTone() {
  tone()
  new MutationObserver(() => tone()).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class'] })
  const root = document.getElementById('root')
  if (root) new MutationObserver(() => tone()).observe(root, { childList: true })
  // the system's light or dark changed: the frame is told even when the page's colour did not
  // (the system redraws the frame its own way)
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => tone(true))
  let wide = 0
  listen(window, 'resize', 'feel.resize', () => { clearTimeout(wide); wide = window.setTimeout(() => tone(), 150) })
  listen(window, 'load', 'feel.load', () => tone())
}

/** The router's way to a place, for the menu bar (components/Shell.tsx gives it; with no
 *  router mounted the page is loaded there). */
let go: ((to: string) => void) | null = null
export function setNavigator(fn: ((to: string) => void) | null) { go = fn }

const PLACES: Record<string, string> = { 'new-task': '/', home: '/', files: '/files', settings: '/settings' }

/** Where a menu item goes: its place, or one of the projects it listed. */
export function placeOf(word: string): string | null {
  if (word in PLACES) return PLACES[word]
  const p = /^project:([A-Za-z0-9-]{1,64})$/.exec(word)
  return p ? `/p/${p[1]}` : null
}

/** New Task: Home's own box takes the typing (once it is there). */
function focusNewTask() {
  const sel = '[data-testid="new-input"], [data-testid="home-drop"] textarea, [data-testid="home-drop"] input:not([type="file"])'
  let frames = 0
  const look = () => {
    const el = document.querySelector<HTMLInputElement>(sel)
    if (el && !el.disabled) { el.focus(); return }
    if (++frames < 90) requestAnimationFrame(look)
  }
  look()
}

/** A menu bar item was chosen (desktop/src-tauri/src/menu.rs): the page hears it as an
 *  `app-menu` event (its detail the item's word) and goes where it says. */
function onMenuEvent(e: Event) {
  const word = (e as CustomEvent<string>).detail
  const to = placeOf(word)
  if (!to) return
  if (location.pathname + location.search !== to) {
    if (!go) { location.assign(to); return }
    go(to)
  }
  if (word === 'new-task') focusNewTask()
}

function watchMenu() {
  const b = bridge()
  if (!b?.onMenu) return
  listen(window, 'app-menu', 'feel.app-menu', onMenuEvent)
  b.onMenu((word) => window.dispatchEvent(new CustomEvent('app-menu', { detail: word }))).catch(() => undefined)
}

function install() {
  if (typeof window === 'undefined') return
  const root = document.documentElement
  root.classList.add(`os-${os}`)
  if (!inApp()) return
  root.classList.add('in-app')
  if (bridge()?.frame === 'overlay') root.classList.add('frame-overlay')
  listen(window, 'keydown', 'feel.keydown', onKey, true)
  listen(window, 'mousedown', 'feel.mousedown', onMouseDown, true)
  listen(window, 'mouseup', 'feel.mouseup', onMouseUp, true)
  listen(window, 'auxclick', 'feel.auxclick', onAuxClick, true)
  listen(window, 'click', 'feel.click', onClick, true)
  listen(window, 'dragstart', 'feel.dragstart', onDragStart, true)
  listen(window, 'pointerdown', 'feel.form.pointerdown', noFormMemory, true)
  listen(window, 'focusin', 'feel.form.focusin', noFormMemory, true)
  // once per page (the dev server's live reload loads this module again)
  const w = window as unknown as { __appWatched?: boolean }
  if (bridge() && !w.__appWatched) {
    w.__appWatched = true
    watchTone()
    watchMenu()
  }
}
install()

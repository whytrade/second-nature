// The clipboard, as the context menu and the copy buttons use it. Copying and cutting
// always work from a click (the browser's own command). Reading is the hard part: on an
// address that is not https or this computer (the desktop app on another computer's
// workspace) a browser gives the page no clipboard at all. So Paste reads, in order:
// the app's native side (`clipboard_text`, when the installed app has it), the browser's
// clipboard where the address allows it, and else what was copied or cut in this window
// since it last had the focus (anything outside may have changed it since).
import { bridge, inApp, listen } from './feel'

type Native = { has?: boolean; text?: string }

let mine: string | null = null
let native: boolean | null = null // null: not asked yet; false: this app has no such command

async function nativeCall(args: Record<string, unknown>): Promise<Native | null> {
  const b = bridge()
  if (!b || native === false) return null
  try {
    const r = (await b.call('clipboard_text', args)) as Native | null
    native = true
    return r ?? null
  } catch {
    native = false // an app from before the command: quietly the web's own ways
    return null
  }
}

const webRead = () => typeof window !== 'undefined' && window.isSecureContext && typeof navigator.clipboard?.readText === 'function'

/** Whether Paste can do anything here (the app's answer once it gave one). */
export function canPaste(): boolean {
  return native === true || webRead() || mine !== null
}

/** Ask the app once whether it can read the clipboard (it says only whether there is text). */
export async function probe(): Promise<boolean> {
  if (native === false || !bridge()) return canPaste()
  const r = await nativeCall({ read: false })
  return r ? !!r.has || canPaste() : canPaste()
}

/** The clipboard's text, or null when this page cannot know it. */
export async function readText(): Promise<string | null> {
  const n = await nativeCall({ read: true })
  if (n && typeof n.text === 'string') return n.text
  if (webRead()) {
    try { return await navigator.clipboard.readText() } catch { /* refused: fall through */ }
  }
  return mine
}

/** Copy text from a click, wherever the page is served (a hidden field and the browser's
 *  own copy command where the clipboard API is not given). */
export function copyText(text: string): boolean {
  const before = document.activeElement as HTMLElement | null
  const sel = document.getSelection()
  const ranges = sel ? Array.from({ length: sel.rangeCount }, (_, i) => sel.getRangeAt(i)) : []
  const ta = document.createElement('textarea')
  ta.value = text
  ta.setAttribute('readonly', '')
  ta.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;pointer-events:none'
  document.body.appendChild(ta)
  ta.select()
  let ok: boolean
  try { ok = document.execCommand('copy') } catch { ok = false }
  ta.remove()
  before?.focus?.({ preventScroll: true })
  if (sel) { sel.removeAllRanges(); ranges.forEach((r) => sel.addRange(r)) }
  if (ok) mine = text
  else void nativeCall({ read: false, text }).then((r) => { if (r) mine = text })
  return ok
}

/** What a copy or cut put on the clipboard, read as it happens. */
function remember(e: ClipboardEvent) {
  const set = e.defaultPrevented ? e.clipboardData?.getData('text/plain') : ''
  if (set) { mine = set; return }
  const a = document.activeElement
  if ((a instanceof HTMLInputElement || a instanceof HTMLTextAreaElement) && a.selectionStart !== null && a.selectionEnd !== null) {
    if (a.type === 'password') return
    const t = a.value.slice(a.selectionStart, a.selectionEnd)
    if (t) mine = t
    return
  }
  const t = document.getSelection()?.toString()
  if (t) mine = t
}

function install() {
  if (typeof window === 'undefined') return
  listen(window, 'copy', 'clip.copy', remember)
  listen(window, 'cut', 'clip.cut', remember)
  // Leaving the window: something else may be on the clipboard when it comes back.
  listen(window, 'blur', 'clip.blur', () => { mine = null })
  // Where a browser gives no clipboard (an http address on the network), the copy buttons'
  // `navigator.clipboard.writeText` still works.
  const w = window as unknown as { __appCopy?: (t: string) => boolean }
  if (!w.__appCopy && !('clipboard' in navigator)) {
    const writeText = (t: string) => (w.__appCopy?.(t) ? Promise.resolve() : Promise.reject(new Error('Copy did not work here')))
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
  }
  w.__appCopy = copyText
  if (inApp()) void probe()
}
install()

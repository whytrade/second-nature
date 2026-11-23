import { useId, useMemo, type CSSProperties } from 'react'
import { OWN } from './own'
import { glassMarkup } from './render'
import type { GlassIcon, GlassTone } from './types'

export type GlassName = keyof typeof OWN
export type { GlassTone }
export const GLASS_NAMES = Object.keys(OWN) as GlassName[]

const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;')

/**
 * A glass icon from our own set: a solid body in the tone's colour behind a frosted
 * glass pane. Graphite by default; colour where it carries meaning. At 18px and below
 * it draws `flat` (no blur, opaque pane) so it stays crisp. `icon` draws a body/pane pair
 * that is not in the set (a mark placed on a tile).
 */
export function Glass({ name, icon, size = 20, tone = 'graphite', hue, title, className, style, flat }: {
  name?: GlassName; icon?: GlassIcon; size?: number; tone?: GlassTone; hue?: number; title?: string; className?: string; style?: CSSProperties; flat?: boolean
}) {
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, '')
  const isFlat = flat ?? size <= 18
  const drawing = icon ?? OWN[name ?? 'cube']
  const inner = useMemo(() => glassMarkup(drawing, uid, isFlat), [drawing, uid, isFlat])
  return (
    <svg
      className={`glass gl${isFlat ? ' glass-flat' : ''}${className ? ` ${className}` : ''}`} width={size} height={size} viewBox="0 0 24 24"
      data-tone={tone} data-icon={name ?? 'mark'}
      style={{ flexShrink: 0, display: 'inline-block', verticalAlign: 'middle', overflow: 'visible', ...(hue !== undefined ? { ['--gh' as string]: hue } : null), ...style }}
      {...(title ? { role: 'img', 'aria-label': title } : { 'aria-hidden': true })}
      dangerouslySetInnerHTML={{ __html: (title ? `<title>${esc(title)}</title>` : '') + inner }}
    />
  )
}

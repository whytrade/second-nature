// The workspace's mark: its own logo, made glass by the same process as every other mark
// (lib/logo.ts → glassOf). No logo: nothing at all, and the workspace is shown by its name.
// Settings, the sidebar, the signed-out pages of its own links.
import { useEffect, useState } from 'react'
import { api, type WorkspaceMarkInfo } from '../api/client'
import { markOf, type LogoMark } from '../lib/logo'
import { Glass } from './glass/Glass'

/** `logo`: the logo's URL (or a data URL); none, or no shape in it: renders nothing.
 *  `height`: the box it sits in; a wide logo runs wider, up to `maxWidth`. */
export function OrgMark({ logo, height, maxWidth, name, className }: {
  logo: string | null | undefined; height: number; maxWidth?: number; name?: string; className?: string
}) {
  const [got, setGot] = useState<{ src: string; mark: LogoMark | null } | null>(null)
  useEffect(() => {
    if (!logo) return
    let live = true
    void markOf(logo).then((mark) => { if (live) setGot({ src: logo, mark }) })
    return () => { live = false }
  }, [logo])
  const mark = logo && got?.src === logo ? got.mark : null
  if (!mark) return null
  const bw = mark.box[2] - mark.box[0], bh = mark.box[3] - mark.box[1]
  const maxW = maxWidth ?? height * 3
  // the 24-unit square, sized so the shape is as tall as a mark of this height (20 of 24),
  // or as wide as there is room for
  const size = Math.max(4, Math.min((height * 20) / Math.max(bh, 1), (maxW * 24) / Math.max(bw, 1), (height * 20) / Math.max(bw, bh, 1) * Math.max(1, bw / Math.max(bh, 1))))
  const width = Math.max(height * 0.6, Math.min(maxW, (bw / 24) * size + 2))
  return (
    <span className={`omark${className ? ` ${className}` : ''}`} style={{ width, height }} data-testid="org-mark"
      {...(name ? { role: 'img', 'aria-label': name, title: name } : { 'aria-hidden': true })}>
      <Glass icon={mark.icon} size={size} tone={mark.hue == null ? 'graphite' : 'hue'} hue={mark.hue ?? undefined} />
    </span>
  )
}

/** The signed-in workspace's logo, by the version /auth/me gives (it changes with the picture). */
export const logoUrl = (version: string | null | undefined) => (version ? `/api/settings/workspace/logo?v=${encodeURIComponent(version)}` : null)

/** On a signed-out page of one of the workspace's own links: its mark, if it has a logo. */
export function LinkMark({ join, code, height = 22 }: { join?: string; code?: string; height?: number }) {
  const [m, setM] = useState<WorkspaceMarkInfo | null>(null)
  useEffect(() => {
    let live = true
    const ask = join ? api.joinMark(join) : code ? api.getMark(code) : null
    ask?.then((r) => { if (live) setM(r) }).catch(() => undefined)
    return () => { live = false }
  }, [join, code])
  return m?.logo ? <OrgMark logo={m.logo} height={height} maxWidth={height * 5} name={m.name} /> : null
}

import type { GlassIcon } from './types'

// One construction for every icon (the glass look):
//   1. body   — the solid shape, a vertical gradient in its colour, drawn through a
//               mask that removes whatever the pane covers (the two never double up)
//   2. frost  — the same body again, blurred and masked to the inside of the pane:
//               the colour you see softly through the glass
//   3. pane   — the front shape, a translucent neutral light gradient over the frost
//   4. rim    — a bright crescent along the pane's top edges, fading by mid-height; a
//               faint darker crescent along its bottom; a hairline round it (light theme)
// Small sizes use `flat`: same silhouette, solid body, opaque light pane — no blur,
// no translucency, two clearly separated tones.
// Every colour and opacity is a CSS variable (--glass-*), so tone and theme are CSS.
const stop = (offset: number, v: string, opacity?: number | string) =>
  `<stop offset="${offset}" style="stop-color:var(--glass-${v})${opacity === undefined ? '' : `;stop-opacity:${opacity}`}"/>`
const grad = (id: string, stops: string, y2 = 1) => `<linearGradient id="${id}" x1="0" y1="0" x2="0" y2="${y2}">${stops}</linearGradient>`
const BOX = 'maskUnits="userSpaceOnUse" x="-12" y="-12" width="48" height="48"'

export function glassMarkup(icon: GlassIcon, uid: string, flat: boolean): string {
  const id = (s: string) => `g${uid}-${s}`
  const { body, pane } = icon
  // Rim and edges are built from the pane's filled silhouette (masks), never from its
  // outlines, so panes made of overlapping parts show no seams.
  const edges = grad(id('r'), stop(0, 'rim', 'var(--glass-rim-alpha, .95)') + stop(0.6, 'rim', 0))
    + grad(id('e'), stop(0, 'edge', 0) + stop(0.55, 'edge', 0) + stop(1, 'edge', 'var(--glass-edge-alpha, 0)'))
    + `<mask id="${id('top')}" ${BOX}><path d="${pane}" fill="#fff"/><path d="${pane}" fill="#000" transform="translate(0 1.1)"/></mask>`
    + `<mask id="${id('bot')}" ${BOX}><path d="${pane}" fill="#fff"/><path d="${pane}" fill="#000" transform="translate(0 -.9)"/></mask>`
    + `<filter id="${id('hl')}" x="-20%" y="-20%" width="140%" height="140%"><feMorphology in="SourceAlpha" operator="dilate" radius=".4" result="d"/>`
    + `<feComposite in="d" in2="SourceAlpha" operator="out" result="o"/><feFlood style="flood-color:var(--glass-hairline, transparent)"/><feComposite in2="o" operator="in"/></filter>`
  const finish = `<path d="${pane}" fill="url(#${id('r')})" mask="url(#${id('top')})"/>`
    + `<path d="${pane}" fill="url(#${id('e')})" mask="url(#${id('bot')})"/>`
    + `<path d="${pane}" fill="#000" filter="url(#${id('hl')})"/>`
  if (flat) {
    return `<defs>${grad(id('b'), stop(0, 'body-1') + stop(1, 'body-2'))}${grad(id('pf'), stop(0, 'flat-1') + stop(1, 'flat-2'))}${edges}</defs>`
      + `<path d="${body}" fill="url(#${id('b')})"/><path d="${pane}" fill="url(#${id('pf')})"/>${finish}`
  }
  return `<defs>`
    + grad(id('b'), stop(0, 'body-1') + stop(1, 'body-2'))
    + grad(id('p'), stop(0, 'pane-1', 'var(--glass-pane-alpha, .62)') + stop(1, 'pane-2', 'var(--glass-pane-alpha, .62)'))
    + edges
    + `<mask id="${id('out')}" ${BOX}><rect x="-12" y="-12" width="48" height="48" fill="#fff"/><path d="${pane}" fill="#000"/></mask>`
    + `<mask id="${id('in')}" ${BOX}><path d="${pane}" fill="#fff"/></mask>`
    + `<filter id="${id('blur')}" x="-60%" y="-60%" width="220%" height="220%"><feGaussianBlur stdDeviation="1.6"/></filter>`
    + `</defs>`
    + `<g mask="url(#${id('out')})"><path d="${body}" fill="url(#${id('b')})"/></g>`
    + `<g mask="url(#${id('in')})"><g filter="url(#${id('blur')})"><path d="${body}" fill="url(#${id('b')})"/></g></g>`
    + `<path d="${pane}" fill="url(#${id('p')})"/>`
    + finish
}

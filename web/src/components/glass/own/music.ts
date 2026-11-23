// a music note: stem and flag behind, a glass note head. Our own drawing (MIT).
import { circle, capsule, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: capsule(16, 4.2, 16, 16.6, 2.6) + roundedPoly([[14.8, 2.8], [21, 4.8], [21, 8.6], [14.8, 7.2]], 1.2),
  pane: circle(12.6, 16.8, 3.9),
}
export default icon

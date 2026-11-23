// a warning: triangle behind, a glass exclamation. Our own drawing (MIT).
import { circle, capsule, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: roundedPoly([[12, 2.8], [21.8, 20], [2.2, 20]], 2.4),
  pane: capsule(12, 8.6, 12, 13.4, 2.8) + circle(12, 16.8, 1.6),
}
export default icon

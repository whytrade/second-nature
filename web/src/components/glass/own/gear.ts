// a gear: toothed wheel behind, a glass hub. Our own drawing (MIT).
import { circle, spokes } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: circle(12, 12, 7) + spokes(12, 12, 9.4, 3.6, 8),
  pane: circle(12, 12, 4.6) + circle(12, 12, 1.8, true),
}
export default icon

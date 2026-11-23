// an envelope: body behind, a glass flap. Our own drawing (MIT).
import { rr, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(2.5, 4.8, 19, 14.4, 3),
  pane: roundedPoly([[2.9, 6.4], [21.1, 6.4], [12, 14.6]], 1.8),
}
export default icon

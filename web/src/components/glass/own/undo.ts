// undo: the turning path behind, a glass arrowhead. Our own drawing (MIT).
import { band, arcPts, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: band([[8, 9.6], [14.4, 9.6], ...arcPts(14.4, 14.6, 5, -90, 90, 10), [9.4, 19.6]], 2.8),
  pane: roundedPoly([[3, 9.6], [9.8, 4.2], [9.8, 15]], 1.4),
}
export default icon

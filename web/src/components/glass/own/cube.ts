// a cube: two side faces behind, a glass top face. Our own drawing (MIT).
import { roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: roundedPoly([[3.4, 8.2], [11.4, 12.7], [11.4, 21.6], [3.4, 17.1]], 1.4) + roundedPoly([[12.6, 12.7], [20.6, 8.2], [20.6, 17.1], [12.6, 21.6]], 1.4),
  pane: roundedPoly([[12, 2.8], [20.6, 7.5], [12, 12.1], [3.4, 7.5]], 1.4),
}
export default icon

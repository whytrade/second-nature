// a folded map: middle panel behind, glass outer panels. Our own drawing (MIT).
import { roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: roundedPoly([[8, 3.4], [16, 4.8], [16, 20.6], [8, 19.4]], 1),
  pane: roundedPoly([[2.6, 5.6], [9.4, 3.6], [9.4, 19.4], [2.6, 21.2]], 1.3) + roundedPoly([[14.6, 4.8], [21.4, 3], [21.4, 18.6], [14.6, 20.6]], 1.3),
}
export default icon

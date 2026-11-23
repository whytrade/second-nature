// a plug: prongs and cable behind, a glass plug head. Our own drawing (MIT).
import { capsule, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: capsule(9.4, 2.4, 9.4, 9, 2.2) + capsule(14.6, 2.4, 14.6, 9, 2.2) + capsule(12, 14.6, 12, 21.6, 2.6),
  pane: roundedPoly([[5.4, 7], [18.6, 7], [18.6, 10.8], [15.2, 16.6], [8.8, 16.6], [5.4, 10.8]], 2),
}
export default icon

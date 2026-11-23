// a receipt: torn paper behind, glass printed lines. Our own drawing (MIT).
import { capsule, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: roundedPoly([[4.8, 2.6], [19.2, 2.6], [19.2, 21.4], [16.8, 19.8], [14.4, 21.4], [12, 19.8], [9.6, 21.4], [7.2, 19.8], [4.8, 21.4]], 1),
  pane: capsule(8, 7.4, 16, 7.4, 2.2) + capsule(8, 11.2, 16, 11.2, 2.2) + capsule(8, 15, 12.6, 15, 2.2),
}
export default icon

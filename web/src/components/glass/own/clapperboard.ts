// a clapperboard: striped clapper and slate behind, a glass board. Our own drawing (MIT).
import { rr, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(3, 3.4, 18, 5.2, 1.8) + roundedPoly([[7.4, 3.4], [10, 3.4], [7.6, 8.6], [5, 8.6]], 0.4, true) + roundedPoly([[12.6, 3.4], [15.2, 3.4], [12.8, 8.6], [10.2, 8.6]], 0.4, true) + roundedPoly([[17.8, 3.4], [20.4, 3.4], [18, 8.6], [15.4, 8.6]], 0.4, true) + rr(5, 11.6, 14, 7.6, 2),
  pane: rr(3, 9.4, 18, 11.8, 3),
}
export default icon

// two speech bubbles: one behind, a glass one in front with three dots. Our own drawing (MIT).
import { rr, circle, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(7, 3, 14.5, 10.5, 3.5),
  pane: rr(2.5, 7.5, 14.5, 10.5, 3.5) + roundedPoly([[4.6, 16], [4.6, 21.2], [10, 17]], 0.8) + circle(6.4, 12.75, 1.1, true) + circle(9.75, 12.75, 1.1, true) + circle(13.1, 12.75, 1.1, true),
}
export default icon

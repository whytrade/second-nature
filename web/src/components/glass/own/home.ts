// a house: coloured roof and door behind, a glass house front. Our own drawing (MIT).
import { rr, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: roundedPoly([[2.5, 11.6], [12, 3.2], [21.5, 11.6]], 1.6) + rr(9.6, 13.6, 4.8, 7.4, 1.6),
  pane: rr(5, 9.5, 14, 11.5, 3) + rr(10.2, 14.4, 3.6, 4.8, 1.5, true),
}
export default icon

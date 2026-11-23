// a picture: frame behind, glass hills and sun. Our own drawing (MIT).
import { rr, circle, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(3, 3.8, 18, 16.4, 3.4),
  pane: roundedPoly([[5, 18.2], [10, 10.8], [13.6, 15.8], [15.8, 13.2], [19, 18.2]], 1.2) + circle(16.2, 8.4, 2),
}
export default icon

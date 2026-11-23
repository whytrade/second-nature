// a map pin: ground shadow and centre behind, a glass pin. Our own drawing (MIT).
import { rr, circle, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(8, 19.4, 8, 2.6, 1.3) + circle(12, 9.4, 3.4),
  pane: circle(12, 9.4, 6.8) + roundedPoly([[7, 12.4], [17, 12.4], [12, 21]], 1.4) + circle(12, 9.4, 2.4, true),
}
export default icon

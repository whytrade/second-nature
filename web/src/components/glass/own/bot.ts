// a robot: antenna, ears and eyes behind, a glass face. Our own drawing (MIT).
import { rr, circle, capsule } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: capsule(12, 3.2, 12, 6.8, 1.8) + circle(12, 2.9, 1.7) + rr(1.8, 10.2, 3, 5.2, 1.5) + rr(19.2, 10.2, 3, 5.2, 1.5) + circle(9.2, 12.6, 2.2) + circle(14.8, 12.6, 2.2),
  pane: rr(4, 6.2, 16, 13.6, 4.2) + circle(9.2, 12.6, 1.7, true) + circle(14.8, 12.6, 1.7, true),
}
export default icon

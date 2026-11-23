// a server: the rack behind, glass units in front. Our own drawing (MIT).
import { rr, circle } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(4.2, 2.6, 15.6, 18.8, 2.4),
  pane: rr(3, 3.4, 18, 7.6, 2.6) + rr(3, 13, 18, 7.6, 2.6) + circle(7, 7.2, 1.15, true) + circle(7, 16.8, 1.15, true),
}
export default icon

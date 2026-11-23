// a cloud: the sun behind, a glass cloud. Our own drawing (MIT).
import { rr, circle } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: circle(15.6, 8.6, 5.4),
  pane: circle(8.8, 13.6, 4.4) + circle(14, 11.6, 5.2) + rr(4.4, 13, 16.4, 7.4, 3.7),
}
export default icon

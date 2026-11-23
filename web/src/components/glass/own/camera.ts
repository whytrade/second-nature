// a camera: viewfinder and lens behind, a glass body with a lens opening. Our own drawing (MIT).
import { rr, circle } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(7.8, 3.4, 8.4, 5, 1.8) + circle(12, 13.6, 3.2),
  pane: rr(2.5, 6.5, 19, 14, 3.5) + circle(12, 13.6, 3.9, true),
}
export default icon

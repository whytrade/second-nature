// a globe: a sphere behind, glass meridian and equator in front. Our own drawing (MIT).
import { circle, capsule, ellipse } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: circle(12, 12, 9.6),
  pane: ellipse(12, 12, 4.6, 9.6) + ellipse(12, 12, 2.4, 7.6, true) + capsule(3.2, 12, 20.8, 12, 2.2),
}
export default icon

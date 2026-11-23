// a branch: paths behind, glass nodes. Our own drawing (MIT).
import { circle, capsule, band, curve } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: capsule(6.4, 4.6, 6.4, 19.4, 2.4) + band(curve([6.4, 15.2], [6.6, 8.6], [17.6, 7.4], 8), 2.4),
  pane: circle(6.4, 4.6, 2.9) + circle(6.4, 19.4, 2.9) + circle(17.6, 7.4, 2.9),
}
export default icon

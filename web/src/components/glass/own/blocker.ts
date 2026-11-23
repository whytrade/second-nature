// a blocker: octagon behind, a glass bar across. Our own drawing (MIT).
import { capsule, roundedPoly, polyPts } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: roundedPoly(polyPts(12, 12, 9.8, 8, 22.5), 1.8),
  pane: capsule(6.8, 12, 17.2, 12, 3.4),
}
export default icon

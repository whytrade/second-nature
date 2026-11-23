// a video camera: lens and back plate behind, a glass body. Our own drawing (MIT).
import { rr, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: roundedPoly([[13.6, 10.3], [21.2, 6.8], [21.2, 17.2], [13.6, 13.7]], 1.4) + rr(4.6, 8, 9.6, 8, 2),
  pane: rr(2.6, 6, 13.6, 12, 3.4),
}
export default icon

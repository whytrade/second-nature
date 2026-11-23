// upload: a tray behind, a glass arrow rising out of it. Our own drawing (MIT).
import { rr, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(3, 13.4, 18, 7.6, 3),
  pane: roundedPoly([[12, 2.8], [18.2, 9.4], [14.3, 9.4], [14.3, 16.6], [9.7, 16.6], [9.7, 9.4], [5.8, 9.4]], 1.2),
}
export default icon

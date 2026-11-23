// download: a tray behind, a glass arrow dropping into it. Our own drawing (MIT).
import { rr, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(3, 13.4, 18, 7.6, 3),
  pane: roundedPoly([[12, 18], [18.2, 11.4], [14.3, 11.4], [14.3, 2.8], [9.7, 2.8], [9.7, 11.4], [5.8, 11.4]], 1.2),
}
export default icon

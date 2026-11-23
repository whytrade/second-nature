// lightning: a coloured bolt behind, a glass bolt in front. Our own drawing (MIT).
import { roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: roundedPoly([[16, 1.6], [7, 12.8], [13.2, 12.8], [12.2, 20.8], [21.4, 9.2], [15.2, 9.2]], 1.3),
  pane: roundedPoly([[13, 3.2], [4, 14.4], [10.2, 14.4], [9.2, 22.4], [18.4, 10.8], [12.2, 10.8]], 1.3),
}
export default icon

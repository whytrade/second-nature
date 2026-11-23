// a paper plane: lower wing behind, a glass upper wing. Our own drawing (MIT).
import { roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: roundedPoly([[9.6, 11.6], [21.5, 2.9], [14, 21.4]], 1.4),
  pane: roundedPoly([[2.5, 10.4], [21.5, 2.9], [11.2, 14.2]], 1.4),
}
export default icon

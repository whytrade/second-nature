// a flag: pole and a back cloth behind, a glass cloth. Our own drawing (MIT).
import { capsule, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: capsule(5.4, 3, 5.4, 21.2, 2.2) + roundedPoly([[7.4, 5.6], [20.6, 5.6], [17.8, 10.6], [20.6, 15.6], [7.4, 15.6]], 1.6),
  pane: roundedPoly([[6, 3.6], [19.2, 3.6], [16.4, 8.6], [19.2, 13.6], [6, 13.6]], 1.6),
}
export default icon

// a megaphone: bell rim and handle behind, a glass cone. Our own drawing (MIT).
import { rr, capsule, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: rr(15.2, 2.6, 5.4, 18.8, 2.7) + capsule(8.4, 15.4, 9.6, 20.2, 2.4),
  pane: roundedPoly([[3.4, 8.8], [17.6, 3.6], [17.6, 20.4], [3.4, 15.2]], 1.8),
}
export default icon

// a rocket: fins, flame and porthole behind, a glass hull. Our own drawing (MIT).
import { circle, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: roundedPoly([[7.6, 11.2], [3.4, 17.8], [8.6, 17.4]], 1.2) + roundedPoly([[16.4, 11.2], [20.6, 17.8], [15.4, 17.4]], 1.2) + roundedPoly([[9.6, 17.4], [14.4, 17.4], [12, 22]], 1) + circle(12, 9.6, 2.8),
  pane: 'M12 2.4Q17.2 5.8 16.6 12.6L15.6 18.2H8.4L7.4 12.6Q6.8 5.8 12 2.4Z' + circle(12, 9.6, 2.1, true),
}
export default icon

// an hourglass: caps and sand behind, glass bulbs. Our own drawing (MIT).
import { capsule, roundedPoly } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: capsule(5, 3.4, 19, 3.4, 2.6) + capsule(5, 20.6, 19, 20.6, 2.6) + roundedPoly([[8.2, 19.2], [15.8, 19.2], [12, 15]], 1),
  pane: 'M7 4.4H17Q17 9.8 13.2 12Q17 14.2 17 19.6H7Q7 14.2 10.8 12Q7 9.8 7 4.4Z',
}
export default icon

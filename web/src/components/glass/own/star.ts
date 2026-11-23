// stars: a coloured star behind, a glass star in front. Our own drawing (MIT).
import { roundedPoly, starPts } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: roundedPoly(starPts(15, 9.8, 7.6, 3.4, 5), 1.2),
  pane: roundedPoly(starPts(10.6, 13.4, 8.6, 3.9, 5), 1.4),
}
export default icon

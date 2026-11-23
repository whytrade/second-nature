// a trophy: handles, stem and base behind, a glass cup. Our own drawing (MIT).
import { rr, band, arcPts } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: band(arcPts(6.4, 8.4, 3, 90, 270, 8), 2) + band(arcPts(17.6, 8.4, 3, -90, 90, 8), 2) + rr(10.8, 12.4, 2.4, 7, 1) + rr(7.6, 18.6, 8.8, 2.8, 1.3),
  pane: 'M6.2 3H17.8V9Q17.8 15.2 12 15.2Q6.2 15.2 6.2 9Z',
}
export default icon

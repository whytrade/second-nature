// headphones: headband behind, glass ear cups. Our own drawing (MIT).
import { rr, band, arcPts } from '../shapes'
import type { GlassIcon } from '../types'

const icon: GlassIcon = {
  body: band(arcPts(12, 12.6, 7.9, 180, 360, 14), 2.6) + rr(3.6, 13.2, 3.6, 6.4, 1.6) + rr(16.8, 13.2, 3.6, 6.4, 1.6),
  pane: rr(2.8, 12, 5.2, 8.6, 2.4) + rr(16, 12, 5.2, 8.6, 2.4),
}
export default icon
